"""Short-lived continuation after an initial navigation hits a login wall."""
import re
import time
from urllib.parse import urlsplit

STOP = ("I couldn't verify the original tab and requested page after sign-in. "
        "Return to the requested page in that same tab and say Continue, or repeat the request.")


def confirmation(text):
    return bool(re.fullmatch(
        r"(?:(?:i(?:['’]m| am| have)?\s+)?(?:signed|logged) in(?: now)?[.,! ]*)?"
        r"(?:please )?(?:continue|resume|keep going|carry on)[.!]?",text.strip(),re.I))


def remember(browser, record, target):
    if not (target and record.get("chat_owner") and browser.claimed_tab_id
            and browser.claimed_tab_id == browser.active_tab_id):
        return False
    url = urlsplit(target)
    if url.scheme != "https" or not url.hostname or url.username is not None or url.password is not None:
        return False
    browser._signin_return = dict(tab=browser.claimed_tab_id,mode=browser.browser_mode,
        port=browser.active_port(),target=target,goal=record["goal"],owner=record["chat_owner"],
        expires=time.monotonic()+900)
    record["signin_return"] = True
    return True


async def restore(browser, record, previous):
    saved = getattr(browser,"_signin_return",None)
    if not (saved and saved["expires"]>time.monotonic() and saved["owner"]
            and saved["owner"]==previous.get("chat_owner")==record.get("chat_owner")
            and saved["goal"]==previous.get("goal")==record.get("goal")
            and saved["mode"]==browser.browser_mode and saved["port"]==browser.active_port()
            and not browser.claimed_tab_id):
        return None
    try:
        tabs = (await browser.manage_tabs("list")).get("tabs",[])
        if not any(t.get("id")==saved["tab"] and t.get("url")==saved["target"] for t in tabs):
            return None
        browser._mission_claim_id = record["mission_id"]
        pinned = await browser.claim_tab(saved["tab"],owner="mission:"+record["mission_id"])
        if (pinned.get("success") and browser.active_tab_id==browser.claimed_tab_id==saved["tab"]
                and browser.current_url==saved["target"] and browser.active_port()==saved["port"]
                and browser.browser_mode==saved["mode"]):
            return pinned
    except Exception:
        return None
    return None
