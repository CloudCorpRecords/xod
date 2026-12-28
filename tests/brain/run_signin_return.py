"""No browser, accounts or model. Fail closed if a sign-in handoff changes."""
import asyncio
from pathlib import Path
import sys
from types import SimpleNamespace
from unittest.mock import AsyncMock

sys.path.insert(0,str(Path(__file__).resolve().parents[2]))
from app.services import browser_signin as S


async def run():
    from app.services import browser_labels
    for text in ["Continue", "I'm signed in now, continue", "Logged in. Please resume!", "keep going"]:
        assert S.confirmation(text)
    for text in ["continue and submit", "don't continue", "resume with a different account"]:
        assert not S.confirmation(text)
    target="https://portal.example/account"
    prior=dict(goal="Read my balance",chat_owner="one",mission_id="old")
    current=dict(prior,mission_id="new")
    sb=SimpleNamespace(active_tab_id="original",claimed_tab_id="original",browser_mode="sandbox",
                       active_port=lambda:12345,current_url="https://portal.example/login")
    for bad in ["","http://portal.example/account","https://user@portal.example/account"]:
        assert not S.remember(sb,prior,bad)
    assert S.remember(sb,prior,target)
    assert set(prior)=={"goal","chat_owner","mission_id","signin_return"}
    sb.claimed_tab_id=None
    sb.active_tab_id="decoy"
    sb.manage_tabs=AsyncMock(return_value=dict(tabs=[dict(id="decoy",url=target)]))
    sb.claim_tab=AsyncMock()
    assert not await S.restore(sb,current,prior)
    sb.manage_tabs.return_value["tabs"].append(dict(id="original",url=target+"?other"))
    assert not await S.restore(sb,current,prior)
    sb.manage_tabs.return_value["tabs"][-1]["url"]=target
    for changes in [dict(goal="different"),dict(chat_owner="two")]:
        assert not await S.restore(sb,dict(current,**changes),prior)
    for key,value in [("mode","user_chrome"),("port",12346),("expires",0)]:
        saved=sb._signin_return[key]
        sb._signin_return[key]=value
        assert not await S.restore(sb,current,prior)
        sb._signin_return[key]=saved
    sb.claimed_tab_id="busy"
    assert not await S.restore(sb,current,prior)
    sb.claim_tab.assert_not_called()
    print("PASS other tab, changed URL, chat, goal, browser mode, endpoint, expiration and existing claim")
    sb.claimed_tab_id=None
    async def claim(tab,owner):
        assert tab=="original" and owner=="mission:new"
        sb.claimed_tab_id=sb.active_tab_id=tab
        return dict(success=True)
    sb.claim_tab=claim
    assert not await S.restore(sb,current,prior)
    sb.claimed_tab_id=None
    sb.current_url=target
    assert await S.restore(sb,current,prior)
    print("PASS page changed while claiming rejected and matching original tab reselected")
    data=dict(url=target,title="Book list",heads=[[1,"Books"],[2,"Mystery"],[2,"History"]])
    sb.evaluate_js=AsyncMock(return_value={"result":data})
    async def read(what):
        return await browser_labels.read(sb,f"Go to {target} and tell me the {what}.")
    assert await read("main heading")=="Books"
    assert await read("title")=="Book list"
    assert await read("section headings")=="- Mystery\n- History"
    assert not await read("title and log out")
    sb.evaluate_js.side_effect=[{"result":data},{"result":dict(data,title="Other")}]
    assert not await read("title")
    sb.active_tab_id="decoy"
    assert not await read("title")
    print("PASS heading, title, section list, changed page, decoy and compound request")


if __name__=="__main__":
    asyncio.run(run())
