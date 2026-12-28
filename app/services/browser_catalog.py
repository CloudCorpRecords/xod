"""Read-only comparisons of explicit, single-price product listings."""
import asyncio
from decimal import Decimal
import re

_COUNT = r"(?:one|two|three|four|five|six|seven|eight|nine|ten|[1-9]|10)"
_ORDER = r"(?:cheapest|least expensive|lowest[- ]priced|most expensive|priciest|highest[- ]priced)"
_ITEM = r"(?:items?|products?|listings?)"
_REQUEST = re.compile(
    r"(?:please )?(?:go to|open|visit|navigate to) (?P<url>https://\S+?)"
    r"(?: and |, (?:then )?|\. )"
    r"(?:(?:tell me |show me )?which (?:the )?(?P<n>"+_COUNT+r" )?"+_ITEM+
    r" (?:on (?:this|the) page )?(?:are|is) (?:the )?(?P<order>"+_ORDER+r")"
    r"|(?:find|show me|list|what are|what is|what's) (?:me )?(?:the )?"
    r"(?P<count>"+_COUNT+r" )?(?P<sort>"+_ORDER+r") "+_ITEM+r")"
    r"(?: on (?:this|the) page)?(?:,? (?:and |plus )?(?:what (?:they|it) costs?(?: together)?|"
    r"give me (?:the |their )?total|(?:their |the )?(?:combined )?total(?: price)?|"
    r"how much (?:do they|does it) cost(?: together)?|add up (?:their |the )?prices))?[.?!]*",re.I)
_PRICE = re.compile(r"([$€£])\s*((?:[1-9]\d{0,2}(?:,\d{3})+|0|[1-9]\d{0,8})(?:\.\d{2})?)")
_SNAPSHOT = r"""(() => {
    const visible = e => {
      if (!e.getClientRects().length || e.closest('[hidden],[inert],[aria-hidden=true],nav,footer,aside') ||
          getComputedStyle(e).visibility !== 'visible') return false;
      for (let p=e;p;p=p.parentElement) if (getComputedStyle(p).opacity==='0') return false;
      return true;
    };
    const text = e => e.innerText.trim().replace(/\s+/g,' ');
    const within = (root,sel) => [...root.querySelectorAll(sel)].filter(visible);
    const main = document.querySelector('main,[role=main]') || document.body;
    const cards = within(main,'[itemtype$="/Product"],[data-product-id],[class$="_item"],' +
      '.product,.product-card,.product-item,article,[role=listitem],li,tr');
    if (cards.length>500) return null;
    const product = '[itemprop=name],[class*="item_name"],[class*="product-name"],[class*="product-title"],' +
      '[data-test$="-name"],[data-testid$="-name"],h1,h2,h3,h4,h5,h6,[role=heading]';
    const amount = '[itemprop=price],[class*="price" i],[data-test$="-price"],[data-testid$="-price"]';
    const rows = [], parents = new Set(), candidates = new Set(cards);
    for (const card of cards) {
      if (!within(card,amount).length) continue;
      for (let anc=card.parentElement;anc && anc!==main;anc=anc.parentElement) {
        if (candidates.has(anc)) parents.add(anc);
      }
    }
    for (const card of cards) {
      if (parents.has(card)) continue;
      const names = within(card,product);
      const cells = within(card,'td,th');
      if (cells.length && !names.length && card.querySelector('td')) names.push(cells[0]);
      const prices = within(card,amount).filter(node=>!within(node,amount).some(e=>/[$€£]/.test(text(e))));
      if (!prices.length && cells.length) prices.push(...cells.filter(c=>/[$€£]/.test(text(c))));
      const content = text(card);
      const listing = card.matches('[itemtype$="/Product"],[data-product-id],.product,.product-card,.product-item,[class$="_item"]');
      if (!prices.length && !listing && !/[$€£]/.test(content) &&
          !(names.length && (card.matches('article,[role=listitem]') || cells.length))) continue;
      if (/\b(?:from|starting at|up to)\s*[$€£]|[$€£]\s*[\d.,]+\s*(?:\/|per |a month|or more|\+)|\b(?:CAD|AUD|NZD|HKD|SGD)\b/i.test(content))
        return null;
      const distinct = list => [...new Set(list.map(text).filter(Boolean))];
      const labels = distinct(names), values = distinct(prices);
      if (labels.length!==1 || values.length!==1 || !labels[0] || labels[0].length>160 || values[0].length>32 ||
          (text(card).match(/[$€£]/g)||[]).length!==1 || within(card,'del,s,strike').length) return null;
      rows.push([labels[0],values[0]]);
      if (rows.length>200) return null;
    }
    return {url:location.href,rows};
})()"""


def comparison(rows, n, descending):
    from app.services.web_watch import _plain
    if not isinstance(rows,list) or not max(2,n)<=len(rows)<=200:
        return
    products = []
    currency = None
    names = set()
    for row in rows:
        if not isinstance(row,list) or len(row)!=2 or not all(isinstance(v,str) for v in row):
            return
        name, price = row
        match = _PRICE.fullmatch(price)
        if (not match or currency and match[1]!=currency or not name.strip() or len(name)>160
                or name.casefold() in names or re.search(r"[\x00-\x1f]",name)):
            return
        currency = match[1]
        names.add(name.casefold())
        products.append((Decimal(match[2].replace(",","")),name))
    products.sort(key=lambda item:item[0],reverse=descending)
    total = sum(price for price,_ in products[:n])
    count = str(n)+" " if n>1 else ""
    result = [f"**{currency}{total:,.2f}** for the {count}{'most expensive' if descending else 'cheapest'} "
              f"{'items' if n!=1 else 'item'} among {len(products)} listings on this page."]
    result.extend(f"- {_plain(name)} — {currency}{price:,.2f}" for price,name in products[:n])
    if n<len(products) and products[n][0]==products[n-1][0]:
        result.append("There was a tie. I used the order on the page.")
    return "\n".join(result)


def requested(goal):
    return bool(_REQUEST.fullmatch(" ".join(goal.split())))


async def read(browser, goal):
    match = _REQUEST.fullmatch(" ".join(goal.split()))
    if not match or match["url"]!=browser.current_url:
        return
    tab = browser.claimed_tab_id
    if not tab or tab!=browser.active_tab_id:
        return
    async def sample():
        data = (await browser.evaluate_js(_SNAPSHOT)).get("result")
        if (isinstance(data,dict) and browser.active_tab_id==browser.claimed_tab_id==tab
                and data.get("url")==browser.current_url==match["url"]):
            return data.get("rows")
    rows = await sample()
    if not rows:
        return
    await asyncio.sleep(.25)
    if rows!=await sample():
        return
    count = (match["n"] or match["count"] or "1").strip().lower()
    number = int(count) if count.isdigit() else "zero one two three four five six seven eight nine ten".split().index(count)
    order = (match["order"] or match["sort"]).lower()
    return comparison(rows,number,order.startswith(("most","priciest","highest")))
