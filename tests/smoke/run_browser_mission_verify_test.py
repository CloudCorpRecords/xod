"""
browser missions, verified step execution (AGE-100): the mission engine holds
the tab claim, a step counts only when its landing check passes, and a missed
verifiable step is retried once through a re-resolved element.

The browser is faked at the service surface (no Chrome, no model): a scripted
fake LLM returns a fixed plan sequence, and the fake page implements the trap
this work exists for, a type that reports success while the value never
sticks. The mission's own code (guards, dispatch, landing checks, recovery,
audit records) is the real code throughout.

Scenarios:
  A happy path with a sticky field: the type misses, the read-back catches it,
    the recovery retry lands it; the claim is taken at the start and released
    at the end; audit steps carry verified/landing/recovered.
  B a field that never takes the value: the step is recorded failed with the
    landing miss named, and the mission record stays honest.
  C the configurable step ceiling (XOD_MISSION_MAX_STEPS) stops a mission
    that would otherwise scroll forever.
  D the wall-clock budget (XOD_MISSION_WALL_SEC) stops a slow mission cleanly.
  E a browser restart mid-mission (claim cleared) is repaired by re-pinning
    at the top of the next step.

Run: python tests/smoke/run_browser_mission_verify_test.py
"""
import asyncio, json, os, re, sys, tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
TMP = Path(tempfile.mkdtemp(prefix="xod_mission_verify_"))
os.environ.update({"XOD_DATA_DIR": str(TMP / "data"), "XOD_NO_UPDATE_CHECK": "1", "XOD_SPEECH": "off",
                   "XDG_CONFIG_HOME": str(TMP / "config"),
                   "XDG_DATA_HOME": str(TMP / "share"),
                   "PYTHON_KEYRING_BACKEND": "tests.support.filekeyring.FileKeyring",
                   "XOD_TEST_KEYRING_FILE": str(TMP / "keys.json"), "XOD_SECRETS_SERVICE": "Xod test keys",
                   "XOD_MISSION_VISION": "never"})
(TMP / "data").mkdir(parents=True)
backend = Path(os.environ.get("XOD_BENCH_BACKEND", str(ROOT))).resolve()
sys.path[:0] = [str(backend), str(ROOT)]

from app import paths
assert Path(paths.__file__).resolve().parent == backend / "app", paths.__file__
paths.DEV_ENV_PATH = TMP / "absent.env"

results = []

def check(name, cond, detail=""):
    results.append((name, bool(cond)))
    print(("PASS " if cond else "FAIL ") + name + (f"  {detail}" if detail and not cond else ""))


ELEMENTS = [
    {"index": 1, "tag": "input", "type": "search", "text": "", "label": "Search"},
    {"index": 2, "tag": "input", "type": "text", "text": "", "label": "Full name"},
    {"index": 3, "tag": "input", "type": "checkbox", "text": "Agree", "label": "Agree"},
    {"index": 4, "tag": "button", "type": "", "text": "More details", "label": ""},
]
LABELS = {1: "Search", 2: "Full name", 3: "Agree", 4: ""}
PAGE_TEXT = "Form page. Full name field, Agree checkbox, More details button."


class FakePage:
    def __init__(self, sticky_drops=0):
        self.values = {}
        self.checked = {}
        self.sticky_drops = sticky_drops   # types into field 2 that silently do not stick
        self.drop_all_types = False


def make_service(script, page, llm_delay=0.0):
    from app.services.browser_sandbox import BrowserSandboxService
    from app.services import llm as llm_mod
    import app.services.vision as vision_mod

    sb = BrowserSandboxService()
    log = {"claims": [], "releases": 0, "interacts": []}
    queue = list(script)

    async def fake_chat(messages=None, **kwargs):
        if llm_delay:
            await asyncio.sleep(llm_delay)
        if queue:
            return {"content": queue.pop(0), "_provider": "fake", "_example_id": ""}
        return {"content": '{"tips": []}', "_provider": "fake", "_example_id": ""}
    llm_mod.llm_service.chat_completion = fake_chat

    async def fake_main_sees():
        return True
    vision_mod.main_sees = fake_main_sees

    async def navigate(url):
        sb.current_url = url
        sb.current_title = "Form"
        return {"success": True}
    sb.navigate = navigate

    async def claim_tab(tab_id=None, owner="run"):
        log["claims"].append(owner)
        sb.claimed_tab_id = "tab1"
        sb.claim_owner = owner
        return {"success": True, "claimed_tab_id": "tab1", "owner": owner}
    sb.claim_tab = claim_tab

    def release_tab_claim():
        log["releases"] += 1
        sb.claimed_tab_id = None
        sb.claim_owner = None
        return {"success": True}
    sb.release_tab_claim = release_tab_claim

    async def manage_tabs(action="list", target_id=None, url="about:blank"):
        tab = {"id": "tab1", "type": "page", "title": sb.current_title, "url": sb.current_url}
        if action == "list":
            return {"success": True, "tabs": [tab], "active_tab_id": "tab1", "count": 1}
        return {"success": True, "action": action}
    sb.manage_tabs = manage_tabs

    async def observe(max_results=70, **kwargs):
        sb.indexed_elements = [dict(e) for e in ELEMENTS]
        return {"success": True, "elements": sb.indexed_elements}
    sb.observe = observe

    async def extract_clean_markdown(max_length=40000):
        return {"markdown": PAGE_TEXT}
    sb.extract_clean_markdown = extract_clean_markdown

    async def detect_captcha():
        return {}
    sb.detect_captcha = detect_captcha

    async def take_screenshot(**kwargs):
        return {}
    sb.take_screenshot = take_screenshot

    async def wait_ready(timeout=4.0):
        return None
    sb._wait_for_page_ready = wait_ready

    async def page_text_snapshot():
        return PAGE_TEXT
    sb._page_text_snapshot = page_text_snapshot

    async def page_tab_ids():
        return ["tab1"]
    sb._page_tab_ids = page_tab_ids

    async def tabs_block():
        return "TABS: 1 open (tab 1: Form)"
    sb._tabs_block = tabs_block

    async def invalid_form_fields():
        return []
    sb._invalid_form_fields = invalid_form_fields

    async def interact_by_index(index=None, action="click", text=None, press_enter=False,
                                clear_first=True, selector=None, text_target=None):
        log["interacts"].append((action, index, text))
        if action == "type":
            if page.drop_all_types:
                return {"success": True}              # reports success, value never sticks
            if index == 2 and page.sticky_drops > 0:
                page.sticky_drops -= 1
                return {"success": True}              # the sticky trap: silent miss
            page.values[index] = text
            return {"success": True}
        if action == "check":
            page.checked[index] = True
            return {"success": True}
        if action == "uncheck":
            page.checked[index] = False
            return {"success": True}
        return {"success": True}
    sb.interact_by_index = interact_by_index

    async def field_state(index):
        if index in (1, 2):
            return f'"{LABELS[index]}" now = "{page.values.get(index, "")}"'
        if index == 3:
            return f'"Agree" is now {"checked" if page.checked.get(3) else "not checked"}'
        return ""
    sb._field_state = field_state

    async def evaluate_js(expression):
        m = re.search(r'data-xod-idx="(\d+)"', expression or "")
        if m:
            return {"success": True, "result": LABELS.get(int(m.group(1)), "")}
        return {"success": True, "result": ""}
    sb.evaluate_js = evaluate_js

    async def scroll(direction="down", amount=700):
        return {"success": True}
    sb.scroll = scroll

    async def press_key(key, **kwargs):
        log.setdefault("keys", []).append(key)
        return {"success": True}
    sb.press_key = press_key

    async def unstuck(*, capture=True):
        return None
    sb.unstuck = unstuck

    return sb, log


def plan(action, **kw):
    return json.dumps({"action": action, "reasoning": f"scripted {action}", **kw})


async def scenario_a():
    page = FakePage(sticky_drops=1)
    sb, log = make_service([
        plan("type", index=2, text="Ada Lovelace"),
        plan("check", index=3),
        plan("click", index=4),
        plan("finish", answer="Form filled."),
    ], page)
    rec = await sb.run_browser_mission(
        "Fill the form: set Full name to Ada Lovelace and agree to the terms.",
        start_url="http://t.local/form")
    steps = {s["action"]: s for s in rec["steps"] if s["action"] in ("type", "check", "click")}
    check("A1 mission completed", rec["status"] == "completed", rec["status"])
    check("A2 claim taken at start and released at end",
          len(log["claims"]) == 1 and log["releases"] >= 1 and sb.claimed_tab_id is None,
          f"claims={log['claims']} releases={log['releases']} claimed={sb.claimed_tab_id}")
    check("A3 mission record carries the claim", bool(rec.get("claim", {}).get("success")), str(rec.get("claim")))
    t = steps.get("type", {})
    check("A4 sticky type recovered by the retry and marked read-back",
          t.get("status") == "success" and t.get("recovered") is True and t.get("verified") == "read-back",
          str(t))
    c = steps.get("check", {})
    check("A5 check step verified by read-back",
          c.get("status") == "success" and c.get("verified") == "read-back", str(c))
    k = steps.get("click", {})
    check("A6 click step verified by state re-read",
          k.get("status") == "success" and k.get("verified") == "state-read", str(k))
    check("A7 the field really holds the value", page.values.get(2) == "Ada Lovelace", str(page.values))


async def scenario_b():
    page = FakePage()
    page.drop_all_types = True
    sb, log = make_service([
        plan("type", index=2, text="Ada Lovelace"),
        plan("finish", answer="Tried."),
    ], page)
    rec = await sb.run_browser_mission(
        "Fill the form: set Full name to Ada Lovelace.",
        start_url="http://t.local/form")
    t = next((s for s in rec["steps"] if s["action"] == "type"), {})
    check("B1 a type that never lands is recorded failed",
          t.get("status") == "failed" and t.get("verified") == "read-back", str(t))
    check("B2 the landing miss is named in the record",
          "did not land" in str(t.get("reasoning", "")) or "retry also missed" in str(t.get("landing", "")),
          str(t))
    check("B3 claim still released", sb.claimed_tab_id is None and log["releases"] >= 1,
          f"releases={log['releases']}")


async def scenario_c():
    page = FakePage()
    sb, log = make_service([plan("scroll", direction="down")] * 30, page)
    os.environ["XOD_MISSION_MAX_STEPS"] = "5"
    try:
        rec = await sb.run_browser_mission("Scroll the catalog.", start_url="http://t.local/form",
                                           max_steps=25)
    finally:
        os.environ.pop("XOD_MISSION_MAX_STEPS", None)
    check("C1 the configured ceiling stops the mission at 5 steps",
          rec["status"] == "incomplete" and len(rec["steps"]) == 5,
          f"status={rec['status']} steps={len(rec['steps'])}")


async def scenario_d():
    page = FakePage()
    sb, log = make_service([plan("scroll", direction="down")] * 30, page, llm_delay=0.35)
    os.environ["XOD_MISSION_WALL_SEC"] = "0.2"
    try:
        rec = await sb.run_browser_mission("Scroll the catalog.", start_url="http://t.local/form")
    finally:
        os.environ.pop("XOD_MISSION_WALL_SEC", None)
    check("D1 the wall-clock budget stops the mission cleanly",
          rec["status"] == "incomplete" and "time budget" in str(rec.get("final_answer", "")),
          f"status={rec['status']} answer={str(rec.get('final_answer'))[:120]}")
    check("D2 claim released after a budget stop", sb.claimed_tab_id is None,
          f"claimed={sb.claimed_tab_id}")


async def scenario_e():
    page = FakePage()
    sb, log = make_service([
        plan("type", index=1, text="hello"),
        plan("finish", answer="Searched."),
    ], page)
    orig_interact = sb.interact_by_index
    cleared = {"done": False}

    async def interact_then_restart(**kwargs):
        res = await orig_interact(**kwargs)
        if not cleared["done"]:
            cleared["done"] = True
            sb.claimed_tab_id = None        # what restart_browser does to the claim
        return res
    sb.interact_by_index = interact_then_restart
    rec = await sb.run_browser_mission("Search the site for hello.", start_url="http://t.local/form")
    check("E1 mission completed after the restart", rec["status"] == "completed", rec["status"])
    check("E2 the claim was re-pinned at the next step",
          len(log["claims"]) == 2, f"claims={log['claims']}")
    check("E3 the re-pin is in the mission history",
          any("re-pinned" in h for h in rec.get("log", [])), str(rec.get("log", []))[-200:])


async def scenario_lost_tab():
    for mode in ("vanished", "cleared", "busy"):
        sb, log = make_service([plan("type", index=1, text="hello"),
                                plan("type", index=1, text="secret")], FakePage())
        old = sb.interact_by_index
        async def replace(**kw):
            result = await old(**kw)
            sb.active_tab_id = "other"
            if mode == "cleared":
                sb.claimed_tab_id = None
            return result
        sb.interact_by_index = replace
        original_claim = sb.claim_tab
        async def claim(tab_id=None, owner="run"):
            if mode == "busy" or sb.active_tab_id == "other":
                if mode == "cleared":
                    assert tab_id=="tab1"
                return {"success":False,"error":"missing"}
            return await original_claim(tab_id, owner)
        sb.claim_tab = claim
        original_tabs = sb.manage_tabs
        async def tabs(*args, **kw):
            if sb.active_tab_id == "other":
                return {"success":True,"tabs":[{"id":"other","type":"page","url":"http://t.local/form"}]}
            return await original_tabs(*args, **kw)
        sb.manage_tabs = tabs
        rec = await sb.run_browser_mission("Search for hello then secret.", start_url="http://t.local/form")
        check("No input into another tab after " + mode, rec["status"]=="needs_input"
              and len(log["interacts"]) == (0 if mode=="busy" else 1), str(rec["status"]))

async def scenario_public_form():
    from app.services.browser_sandbox import _public_form_excerpt, _contact_requirements
    example = "indicates a required field\nFirst Name*\nEmail*\nPhone\nYou must complete a second form.*"
    answer = _contact_requirements("What contact details are needed?",example)
    check("Only required contacts and the prerequisite", "Email" in answer and "Phone" not in answer and "second form" in answer)
    check("Unknown field requires review", not _contact_requirements("What contact information?",example+"\nEligibility*"))
    from unittest.mock import AsyncMock
    text="Role description\nApply for this job\nFirst Name*\nEmail*\n"
    goal="What does the application form ask for? Only read it."
    check("Public form instructions visible", "Email" in _public_form_excerpt(goal,"Listing",text))
    check("Verification wall stays blocked",not _public_form_excerpt(goal,"Verify you are human",text))
    check("Submission intent stays blocked",not _public_form_excerpt("Just check and submit my application form","Listing",text))
    for step in (plan("click",index=4),plan("finish",answer="I couldn't access the page.")):
        sb, log = make_service([step],FakePage())
        sb.detect_captcha=AsyncMock(return_value={"has_captcha":True,"type":"verification"})
        sb._page_text_snapshot=AsyncMock(return_value=text)
        result=await sb.run_browser_mission(goal,start_url="http://t.local/form")
        check("No interaction or false success at a protected form",result["status"]=="incomplete" and not log["interacts"],str(result["status"]))


async def scenario_ordered_result():
    from app.services.browser_sandbox import (
        _arrival_hint, _list_arrival, _requested_position, _source_page, _direct_pane_choice, _pane_lookup
    )
    question = "Open the third report on page 2 and leave it open. What is the code?"
    rows = [dict(index=10+i, tag="button", text=name, pane_control=True, disclosure="details",
                 list_position=[i, 3], list_page=2, is_in_viewport=True)
            for i, name in enumerate(("North", "East", "West"), 1)]
    def resolve(items, request=question):
        return _direct_pane_choice(request, (3,2), items, "")
    check("A single complete group resolves by row", (resolve(rows) or {}).get("index")==13)
    check("Incomplete group falls back", not resolve(rows[1:]))
    check("Multiple groups fall back", not resolve(rows + rows))
    check("Conditional requests fall back", not resolve(rows, question+" Only if approved."))
    check("A compound request keeps its planner", not _pane_lookup(question+" Then download the attachment."))
    for key, value in (("disclosure","other"), ("expanded",True), ("is_disabled",True),
                       ("text","East"), ("text","Delete"), ("list_page",3), ("is_in_viewport",False)):
        check("No direct expansion for "+key+"="+str(value), not resolve(rows[:2]+[dict(rows[2], **{key:value})]))
    check("Ordered request requires a keep-open instruction",
          _requested_position("Find the 3rd report on page 2") is None)
    check("Recognize numeric positions", _requested_position("Find the 3rd report on page 2 and leave it open") == (3, 2))
    check("Reject ambiguous or impossible page indicators",
          _source_page("Page 2 of 3\nPage 3 of 4") is None and _source_page("Page 7 of 5") is None)
    listing = "https://docs.example.org/list/2"
    desired = "https://docs.example.org/details/42"
    wrong = "https://docs.example.org/details/43"
    selected = dict(local_link=True, href=desired, list_position=[3, 8])
    check("A redirect cannot borrow the position", _list_arrival(selected, listing, wrong) is None)
    step = dict(url=desired, list_position=(3,8), source_page=2)
    check("Extraction preserves row evidence",
          "item 3 of 8" in _arrival_hint([step, dict(url=desired, action="extract")], desired))
    check("Do not carry position through a different click",
          not _arrival_hint([step, dict(url=desired, action="click")], desired))
    goal = "Open the third report on the second page and keep it open."
    done = plan("finish", answer="The report is open.")
    for restore in (False, True, "reconsider"):
        actions = [plan("click", index=71 if restore else 0), plan("click", index=2),
                   plan("navigate", url=wrong), done]
        if restore == "reconsider":
            actions[2] = plan("navigate", url=listing)
        elif restore:
            actions.append(plan("navigate", url=desired))
        sb, _ = make_service(actions + [done], FakePage())
        sb.active_tab_id = "tab1"
        presses = []
        async def observe(**kwargs):
            sb.indexed_elements = [dict(index=2, text="Report", tag="a", local_link=True,
                                        href=desired, list_position=[3, 8], is_in_viewport=True)]
            return {"elements": sb.indexed_elements}
        async def read(**kwargs):
            return {"markdown": "Reports\n- Page 2 of 5" if sb.current_url == listing else "Annual report"}
        async def click(index=None, **kwargs):
            presses.append(index)
            sb.current_url = desired
            return {"success": True}
        sb.observe, sb.extract_clean_markdown, sb.interact_by_index = observe, read, click
        rec = await sb.run_browser_mission(goal, start_url=listing, max_steps=9)
        check("Invalid control does not trigger an input", presses == [2], presses)
        if restore == "reconsider":
            check("Reconsider a round trip before leaving the requested page",
                  rec["status"] == "completed" and sb.current_url == desired and not rec.get("return_item_retry"))
            continue
        check("Require the selected report open, restore=" + str(restore),
              rec["status"] == ("completed" if restore else "incomplete") and rec.get("return_item_retry"),
              str((rec["status"], [s["action"] for s in rec["steps"]])))


async def scenario_search_result():
    url = "https://docs.example.org/search.html?q=harbor"
    detail = "https://docs.example.org/library/harbor.html"
    goal = "Search for harbor, open its module page and tell me the version."
    early = plan("finish", answer="The module page says version 4.")
    sb, _ = make_service([early, plan("navigate",url=detail),early], FakePage())
    rec = await sb.run_browser_mission(goal,start_url=url,max_steps=6)
    check("Search snippet cannot replace opening the requested page",
          sb.current_url==detail and rec["status"]=="completed")
    sb, _ = make_service([early]*4, FakePage())
    rec = await sb.run_browser_mission(goal,start_url=url,max_steps=6)
    check("Repeated snippet-only claims stop without a false completion",rec["status"]=="needs_input")
    sb, _ = make_service([early], FakePage())
    rec = await sb.run_browser_mission("Search for harbor and summarize the results.",start_url=url)
    check("A results-only request may end on search",rec["status"]=="completed")
    sb, _ = make_service([plan("finish",answer="No matching results were found.")], FakePage())
    async def empty_results(**kwargs):
        return {"markdown":"Search results. No matching results."}
    sb.extract_clean_markdown = empty_results
    rec = await sb.run_browser_mission(goal,start_url=url,max_steps=3)
    check("A verified empty search may end without an opened result",rec["status"]=="completed")


async def main():
    from app.services.browser_sandbox import _unsupported_session_identity as unsupported
    check("Logout alone cannot prove the account name",
          unsupported("You're logged in as tomsmith.", "Secure Area. Logout"))
    check("Do not conflate the recipient with the signed-in identity",
          unsupported("Signed in as **sam@example.net**", "Signed in as riley@example.net. To sam@example.net"))
    check("A matching account label is supported",
          not unsupported("You're logged in as sam@example.net.", "Signed in as sam@example.net"))
    for followup, expected in ((plan("finish",answer="The heading is Form."),"completed"),
                               (plan("click",index=4),"needs_input")):
        sb, log = make_service([plan("finish",answer="You're logged in as tomsmith."),followup],FakePage())
        result = await sb.run_browser_mission("Read the heading in the tab where I'm logged in.",
                                              start_url="http://t.local/form",max_steps=5)
        check("Identity correction is read-only and ends "+expected,
              result["status"]==expected and not log["interacts"] and "tomsmith" not in result["final_answer"],
              result["final_answer"])
    sb, log = make_service([plan("click",index=4),plan("click",index=4)],FakePage())
    sb.active_tab_id = "tab1"
    press = sb.interact_by_index
    async def blocked_popup(*args, **kwargs):
        return dict(await press(*args, **kwargs), popup_expected=True)
    sb.interact_by_index = blocked_popup
    result = await sb.run_browser_mission("Open More details in the linked tab.",
                                          start_url="http://t.local/form", max_steps=4)
    check("Blocked popup stops without replaying the launcher",
          result["status"]=="needs_input" and "delayed popup" in result["final_answer"]
          and len(log["interacts"])==1, result["final_answer"])
    for request, expected in (({"key":"Tab"},["Tab"]),({"text":"ArrowDown"},["ArrowDown"]),
                              ({"key":"Ctrl+A"},["Ctrl+A"]),({"text":"Shift+Tab"},["Shift+Tab"]),
                              ({"key":"Ctrl+A","text":"Enter"},[]),
                              ({"key":"Backspace","modifiers":["Control"]},[]),
                              ({"text":"Enter","key":"Tab"},[]),({},[])):
        sb, log = make_service([plan("press_key",**request),plan("finish",answer="Checked focus.")],FakePage())
        result = await sb.run_browser_mission("Use the requested key and check the current focus.",
                                              start_url="http://t.local/form",max_steps=3)
        check("Keyboard plan "+repr(request), log.get("keys",[])==expected
              and (bool(expected) or result["status"]=="needs_input"),str(log.get("keys")))
    from unittest.mock import patch
    for key in ("Enter", "Space"):
        with patch.dict(ELEMENTS[-1], text="Send", focused=True), patch(
                "app.services.sentinel.permissionless_mode",return_value=False):
            sb, log = make_service([plan("press_key",key=key)], FakePage())
            result = await sb.run_browser_mission("Prepare the message as a draft.",
                                                  start_url="http://t.local/form",max_steps=3)
            check("Focused Send button "+key, not log.get("keys") and result["status"]!="completed",result["status"])
    await scenario_ordered_result()
    await scenario_search_result()
    await scenario_public_form()
    await scenario_a()
    await scenario_b()
    await scenario_c()
    await scenario_d()
    await scenario_e()
    await scenario_lost_tab()
    failed = [r for r in results if not r[1]]
    print(f"\n{len(results) - len(failed)}/{len(results)} checks passed")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
