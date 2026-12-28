"""Unfamiliar layouts, live DOM changes and ambiguous price formats in isolated Chrome."""
import asyncio
import json
import socket
from pathlib import Path
from unittest.mock import AsyncMock

from run_job_constraints import tmp
from app.services import browser_catalog as C, browser_sandbox as bs


async def run():
    base="https://shop.example/catalog"
    goal=f"Open {base} and find the two cheapest products and add up their prices."
    assert C.requested(goal)
    assert C.requested(f"Can you find the cheapest item across the first 3 pages on {base}?")
    assert not C.requested(f"Find the cheapest item across the first 3 pages on {base} and buy it")
    assert not C.requested(goal[:-1]+" across the first 11 pages")
    two = base+"?page=2"
    assert C._next(base,[two])==two
    assert C._next(two,[base+"?page=3"])==base+"?page=3"
    assert C._next(base+"?sort=asc",[base+"?sort=asc&page=2"])
    for links in [[],[two,two],[base],[two+"#other"],[base+"?page=3"],[base+"?page=2&buy=1"],
                  [two.replace("shop.","other.")],[two.replace("https","http")],[base+"/logout"]]:
        assert not C._next(base,links)
    print("PASS bounded pagination, filters, origin checks and ambiguous targets")
    for s in [" and check out"," and buy them"," but only red ones"," and save them"," and email me"]:
        assert not C.requested(goal[:-1]+s)
    assert not C.requested("Explain how to find the cheapest product")
    assert not C.requested("Open https://example.org and list the cheapest flights")
    for invalid in ["$2 to $3","-$2","$0.99/month","$10,50","€8.20","$2.000","Buy now","From $1","US$1.00"]:
        assert not C.comparison([["First","$4.00"],["Second",invalid]],1,False)
    assert not C.comparison([["One","$2"],["ONE","$3"]],1,False)
    assert not C.comparison([["One","$2"],["Two","$3"]],3,False)
    assert "£1,200.03" in C.comparison([["Small","£0.01"],["Large","£1,200.02"]],2,False)
    assert "tie" in C.comparison([["First","€1.20"],["Second","€1.20"]],1,True)
    print("PASS request scope, exact decimals, currency, duplicate names, count, ambiguous prices and ties")

    with socket.socket() as sock:
        sock.bind(("127.0.0.1",0))
        sb=bs.BrowserSandboxService(port=sock.getsockname()[1],data_dir=str(Path(tmp.name)/"catalog"))
    try:
        await sb.navigate("about:blank")
        async def sample(html):
            await sb.evaluate_js("document.body.innerHTML="+json.dumps(html))
            res=(await sb.evaluate_js(C._SNAPSHOT)).get("result")
            if res:
                res["url"]=base
            return dict(result=res)
        cards = '<main><article><h3>Rose</h3><div class="price"><span itemprop="price">$13.75</span></div></article>' \
                '<article><h3>Fern</h3><b class="price">$2.99</b></article>' \
                '<article style="display:none"><h3>Hidden</h3><b class="price">$0.01</b></article>' \
                '<article><h3>Iris</h3><b class="price">$4.02</b></article></main>'
        observed=await sample(cards)
        assert observed["result"]["rows"]==[["Rose","$13.75"],["Fern","$2.99"],["Iris","$4.02"]]
        class Tab:
            active_tab_id=claimed_tab_id="original"
            current_url=base
        tab=Tab()
        tab.evaluate_js=AsyncMock(return_value=observed)
        assert "$7.01" in await C.read(tab,goal)
        table=await sample("<table><tr><th>Plan</th><th>Listed price</th></tr>"
                           "<tr><td>Core</td><td>£75</td></tr><tr><td>Plus</td><td>£90</td></tr></table>")
        tab.evaluate_js=AsyncMock(return_value=table)
        highest=await C.read(tab,f"Visit {base} and show me the most expensive item.")
        assert "Plus" in highest and "£90.00" in highest and "Core" not in highest
        print("PASS isolated Chrome article cards, nested and hidden prices, table, lowest pair and highest item")
        assert not (await sample(cards.replace("$4.02","<del>$12.00</del>$4.02")))["result"]
        for replacement in ("From $4.02","$4.02/month","$4.02 CAD",""):
            assert not (await sample(cards.replace("$4.02",replacement)))["result"]
        assert not (await sample(cards.replace('<b class="price">$4.02</b>',"Price unavailable")))["result"]
        tab.evaluate_js=AsyncMock(side_effect=[observed,await sample(cards.replace("$4.02","$9.51"))])
        assert not await C.read(tab,goal)
        tab.active_tab_id="other"
        tab.evaluate_js=AsyncMock()
        assert not await C.read(tab,goal)
        tab.evaluate_js.assert_not_called()
        tab.active_tab_id="original"
        tab.current_url=base+"?different"
        assert not await C.read(tab,goal)
        tab.evaluate_js.assert_not_called()
        assert bs._signin_form([dict(type="password"),dict(type="submit",value="Log in")])
        assert not bs._signin_form([dict(type="password"),dict(type="submit",value="Reset")])
        print("PASS sale ambiguity, changed price, wrong tab and changed URL, password form handling")
    finally:
        await asyncio.to_thread(sb.close)


asyncio.run(run())
