"""Read-only comparisons of explicit, single-price product listings."""
import asyncio
from decimal import Decimal
import re
from urllib.parse import urlsplit

_COUNT = r"(?:one|two|three|four|five|six|seven|eight|nine|ten|[1-9]|10)"
_ORDER = r"(?:cheapest|least expensive|lowest[- ]priced|most expensive|priciest|highest[- ]priced)"
_ITEM = r"(?:items?|products?|listings?)"

def price_sort(goal, question, value):
    """Match a product ranking request to a native price-order label."""
    if not re.fullmatch(r"(?:sort (?:products|items|listings)|product sort)(?: by)?[: ]*",
                        (question or "").strip(), re.I):
        return False
    text = " ".join(goal.lower().split())
    text = re.sub(r"https?://\S+", "", text)
    if re.search(r"\b(?:sort|order by|without sorting|except|unless|instead of|avoid|skip)\b", text):
        return False
    orders = re.findall(r"\b" + _ORDER + r"\b", text)
    if len(orders) != 1 or not re.search(
            r"(?:^|[.!?]\s+|\bthen )(?:please )?(?:put|add|find|show|list|compare) (?:me )?(?:the )?"
            + r"(?:" + _COUNT + r" )?" + _ORDER + r" " + _ITEM + r"\b", text.strip()):
        return False
    direction = "high to low" if orders[0].startswith(("most","priciest","highest")) else "low to high"
    label = " ".join(re.sub(r"[:()\-]", " ", value.lower()).split())
    return label == "price " + direction


_REQUEST = re.compile(
    r"(?:please )?(?:go to|open|visit|navigate to) (?P<url>https://\S+?)"
    r"(?: and |, (?:then )?|\. )"
    r"(?:(?:tell me |show me )?which (?:the )?(?P<n>"+_COUNT+r" )?"+_ITEM+
    r" (?:on (?:this|the) page )?(?:are|is) (?:the )?(?P<order>"+_ORDER+r")"
    r"|(?:find|show me|list|what are|what is|what's) (?:me )?(?:the )?"
    r"(?P<count>"+_COUNT+r" )?(?P<sort>"+_ORDER+r") "+_ITEM+r")"
    r"(?: (?:across|on|from) (?:the )?first (?P<pages>"+_COUNT+r") pages| on (?:this|the) page)?(?:,? (?:and |plus )?(?:what (?:they|it) costs?(?: together)?|"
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
    const label = e => {
      const short = text(e), full = (e.querySelector('a[title]')?.title || '').trim().replace(/\s+/g,' ');
      const prefix = short.replace(/(?:\.\.\.|…)$/,'').trim();
      return prefix.length>=5 && prefix!==short && full.startsWith(prefix) && full.length>short.length &&
             full.length<=160 ? full : short;
    };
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
      const labels = [...new Set(names.map(label).filter(Boolean))], values = distinct(prices);
      if (labels.length!==1 || values.length!==1 || !labels[0] || labels[0].length>160 || values[0].length>32 ||
          (text(card).match(/[$€£]/g)||[]).length!==1 || within(card,'del,s,strike').length) return null;
      rows.push([labels[0],values[0]]);
      if (rows.length>200) return null;
    }
    const next = [...document.querySelectorAll('a[href]')].filter(a =>
      a.getClientRects().length && getComputedStyle(a).visibility==='visible' &&
      !a.closest('[hidden],[inert],[aria-hidden=true],[aria-disabled=true]') &&
      !a.hasAttribute('download') && (a.relList.contains('next') ||
      /^next(?: page)?[ ›»→]*$/i.test(a.getAttribute('aria-label')||text(a))));
    return {url:location.href,rows,next:[...new Set(next.map(a=>a.href))]};
})()"""


def comparison(rows, n, descending, pages=1, sources=None):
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
    scope = "on this page" if pages==1 else f"across {pages} pages"
    result = [f"**{currency}{total:,.2f}** for the {count}{'most expensive' if descending else 'cheapest'} "
              f"{'items' if n!=1 else 'item'} among {len(products)} listings {scope}."]
    for price,name in products[:n]:
        source = f" (page {sources[name]})" if pages>1 and sources else ""
        result.append(f"- {_plain(name)} — {currency}{price:,.2f}{source}")
    if n<len(products) and products[n][0]==products[n-1][0]:
        result.append("There was a tie. I used the order shown.")
    return "\n".join(result)


_DIRECT = re.compile(
    r"(?:can you |could you )?(?P<request>find|show me|list|what are|what is|what's) "
    r"(?P<items>.+?) (?:on|at|from) (?P<url>https://\S+?)(?P<tail> (?:and |plus ).+|[?!]*)",re.I)


def _match(goal):
    text = " ".join(goal.split())
    direct = _DIRECT.fullmatch(text)
    if direct:
        text = f"Open {direct['url']} and {direct['request']} {direct['items']}{direct['tail']}"
    return _REQUEST.fullmatch(text)


# A named, already selected Chrome tab needs no URL or navigation. Only a
# standalone comparison is eligible, never an edit or a second task.
_TAB_COMPARE = re.compile(
    r"(?:in (?:my )?(?:google )?chrome[, ]+)?(?:please )?(?:use|check|look at) (?:the|my|that) "
    r"(?:already open |existing )?[\w -]{2,80} tab"
    r"(?: (?:where |that )?i(?:['’]m| am) (?:already )?(?:signed|logged) in(?:to)?)?"
    r"(?: (?:in|on) (?:my )?(?:google )?chrome)?[.,!? ]+"
    r"(?:what are|which are|what is|what['’]s|show me|list|find) (?:the )?"
    r"(?:(?P<count>"+_COUNT+r") )?(?P<order>"+_ORDER+r") "+_ITEM+
    r"(?: and (?:how much (?:are they|do they cost)(?: together)?|(?:their |the )?(?:combined )?total))?"
    r"[.?!]*(?: (?:just look,? )?(?:don['’]t change anything|read only)[.?!]*)?", re.I)


def tab_comparison(goal):
    match = _TAB_COMPARE.fullmatch(" ".join(goal.split()))
    if match:
        return dict(count=match["count"], order=match["order"], pages=None, sort=None, n=None)


def requested(goal):
    return bool(_match(goal))


def _number(value):
    word = (value or "1").strip().lower()
    return int(word) if word.isdigit() else "zero one two three four five six seven eight nine ten".split().index(word)


def _next(url, links):
    """Only accept a numbered continuation with unchanged origin and filters."""
    if not isinstance(links,list) or len(links)!=1 or not isinstance(links[0],str):
        return
    target = links[0]
    try:
        a,b = urlsplit(url),urlsplit(target)
    except ValueError:
        return
    if (a.scheme!="https" or a.scheme!=b.scheme or a.netloc!=b.netloc or a.username is not None
            or a.fragment or b.fragment or "\\" in target):
        return
    if a.path==b.path:
        parts = a.query.split("&") if a.query else []
        indices = [i for i,q in enumerate(parts) if q.partition("=")[0]=="page"]
        if not indices:
            parts.append("page=2")
        elif len(indices)==1 and re.fullmatch(r"page=[1-9]\d{0,5}",parts[indices[0]]):
            i = indices[0]
            parts[i] = "page="+str(int(parts[i][5:])+1)
        else:
            return
        if b.query=="&".join(parts):
            return target
    elif a.query==b.query:
        page = re.fullmatch(r"(.*/page[-/])([1-9]\d{0,5})(\.html|/)?",a.path)
        if page:
            if b.path==page[1]+str(int(page[2])+1)+(page[3] or ""):
                return target
        else:
            base = a.path.removesuffix("index.html").rstrip("/")+"/"
            if re.fullmatch(re.escape(base)+r"(?:catalogue/)?page(?:-2\.html|/2/?)",b.path):
                return target


class Scan:
    """One page per step so policy, sign-in and steering checks still run."""
    def __init__(self, browser, goal, *, current=None):
        match = current or _match(goal)
        self.url = browser.current_url if current else match["url"]
        self.tab = browser.claimed_tab_id
        self.count = _number(match["n"] or match["count"])
        self.pages = _number(match["pages"])
        self.descending = (match["order"] or match["sort"]).lower().startswith(("most","priciest","highest"))
        self.rows = []
        self.done = 0
        self.sources = {}

    def pinned(self,browser):
        return bool(self.tab and self.tab==browser.claimed_tab_id==browser.active_tab_id
                    and self.url==browser.current_url)

    async def step(self,browser):
        async def sample():
            if self.pinned(browser):
                data = (await browser.evaluate_js(_SNAPSHOT)).get("result")
                if isinstance(data,dict) and self.pinned(browser) and data.get("url")==self.url:
                    return data
        first = await sample()
        if not first or not isinstance(first.get("rows"),list) or not first["rows"]:
            return None,None
        await asyncio.sleep(.25)
        if first!=await sample():
            return None,None
        if not all(isinstance(r,list) and len(r)==2 and isinstance(r[0],str) for r in first["rows"]):
            return None,None
        self.sources.update({r[0]:self.done+1 for r in first["rows"]})
        self.rows.extend(first["rows"])
        self.done += 1
        if self.done==self.pages:
            return comparison(self.rows,self.count,self.descending,self.pages,self.sources),None
        return None,_next(self.url,first.get("next"))


async def read(browser,goal):
    if requested(goal):
        answer,_ = await Scan(browser,goal).step(browser)
        return answer


_CART_STATE = r"""(() => {
    if (!document.body || document.readyState==='loading') return null;
    const visible=el=>el.getClientRects().length && !el.closest('[hidden],[aria-hidden=true]') &&
        getComputedStyle(el).visibility==='visible';
    const rows=[...document.querySelectorAll(
        '.cart_item,.cart-item,.basket-item,[data-cart-item],[data-testid="cart-item"],[data-test="cart-item"]'
    )].filter(visible);
    const page=/(?:^|[\/#_-])(?:cart|basket|bag)(?:[\/#.?_-]|$)/i.test(location.pathname+location.hash);
    if (!rows.length && !page) return false;
    const roots=rows.length ? rows : [document.querySelector('main,[role=main]')||document.body];
    const items=roots.map(row=>[
        row.innerText,
        [...row.querySelectorAll('input[type=number],select,input[name*="qty" i],input[name*="quantity" i]')]
            .filter(e=>visible(e) && !['password','file','hidden'].includes(e.type))
            .map(e=>[e.name,e.value]),
        [...row.querySelectorAll('a[href]')].filter(visible).map(e=>e.href)
    ]);
    const totals=[...document.querySelectorAll('[class*="total" i],[data-test*="total" i]')]
        .filter(visible).map(e=>e.innerText);
    return [location.href,performance.timeOrigin,items,totals];
})()"""


async def cart_state(browser):
    """Bind a plan to its cart view. Only the digest is needed for a follow-up."""
    import hashlib
    import json
    tab = browser.claimed_tab_id
    owner = browser.claim_owner
    if not tab or tab != browser.active_tab_id:
        return
    try:
        data = (await asyncio.wait_for(browser.evaluate_js(_CART_STATE), 3)).get("result")
        if tab != browser.active_tab_id or tab != browser.claimed_tab_id or owner != browser.claim_owner:
            return
        if data is False:
            return False  # A catalog page, not an open cart.
        if not isinstance(data,list) or len(data)!=4 or data[0]!=browser.current_url:
            return
        return tab, owner, hashlib.sha256(json.dumps(data).encode()).digest()
    except Exception:
        return


# Only bind a relative request to a recent, verified shopping cart. Do not
# infer an item from navigation history, a product listing, or model prose.
_CART_EDIT = re.compile(
    r"(?:(?:please|actually|now|instead|can you|could you)[, ]+){0,3}"
    r"(?P<verb>remove|drop|take out|(?:just |only )?keep) (?:only |just )?(?:the )?"
    r"(?P<which>cheaper|cheapest|less expensive|least expensive|pricier|priciest|more expensive|most expensive)"
    r" (?:one|item|product)(?: (?:from|in) (?:my|the) (?:cart|basket|bag))?"
    r"(?:[,.?! ]+(?:and )?(?:(?:tell me |show me )?(?:what(?:['’]s| is) (?:left|still in (?:my|the) cart)"
    r"(?: and how much (?:is it|does it cost))?|(?:what(?:['’]s| is) |give me )?(?:the |my )?(?:new )?total"
    r"|how much (?:is it|is that|now))))?[.?!]*", re.I)


def cart_edit(text):
    match = _CART_EDIT.fullmatch(text.strip())
    if match:
        cheaper = match['which'].lower().startswith(('cheap','less','least'))
        return 'high' if cheaper == match['verb'].lower().endswith('keep') else 'low'


_ROWS = r"""(() => {
    const visible = e => e.checkVisibility({opacityProperty:true,visibilityProperty:true}) &&
        !e.closest('[hidden],[inert],[aria-hidden=true]') && e.getClientRects().length;
    const all = (root, sel) => [...root.querySelectorAll(sel)].filter(visible);
    const rows = all(document,'.cart_item,.cart-item,.basket-item,[data-cart-item],[data-testid="cart-item"],[data-test="cart-item"]');
    return rows.map(row => {
        const one = sel => {
            const matches=all(row,sel);
            return matches.length===1 ? (matches[0].value || matches[0].innerText).trim() : null;
        };
        const remove = /^remove(?: from (?:cart|basket|bag))?$/i;
        const buttons=all(row,'button').filter(b => !b.disabled && !b.matches(':disabled,[aria-disabled=true]') &&
            (!b.hasAttribute('aria-label') || remove.test(b.getAttribute('aria-label').trim())) &&
            !(b.form && b.type==='submit') && remove.test(b.innerText.trim()));
        const button=buttons.length===1 && buttons[0];
        return [one('.inventory_item_name,.product-name,.item-name,[data-test="item-name"],[itemprop=name]'),
                one('.inventory_item_price,.product-price,.item-price,[data-test="item-price"],[itemprop=price]'),
                one('.cart_quantity,.quantity,[data-test="item-quantity"],input[type=number],select[name*=qty i]'),
                button ? button.getAttribute('data-xod-idx') : null];
    });
})()"""


async def cart_rows(browser):
    rows = (await browser.evaluate_js(_ROWS)).get("result")
    if not isinstance(rows, list) or len(rows) not in (1, 2):
        return
    result = []
    for row in rows:
        if not isinstance(row,list) or len(row)!=4:
            return
        name, price, qty, index = row
        match = _PRICE.fullmatch(price or '')
        if not name or len(name)>160 or qty!='1' or not match:
            return
        result.append((Decimal(match[2].replace(',','')),match[1],name,index))
    if len({r[1] for r in result})!=1 or len({r[2] for r in result})!=len(rows):
        return
    return sorted(result)


def item_total_requested(goal):
    """Only summarize simple cart contents, not checkout or delivered costs."""
    text = re.sub(r"https?://\S+", "", goal.lower())
    return (bool(re.search(r"\b(?:put|add) (?:the )?(?:two|2) "+_ORDER+r" "+_ITEM+
                           r" (?:in|into|to) (?:my|the) (?:cart|basket)\b", text))
            and not re.search(r"\b(?:fees?|tax(?:es)?|shipping|delivery|discounts?|coupons?|refunds?|"
                              r"promo|currency|compare|each store|including|excluding|payment|purchase)\b", text)
            and bool(re.search(r"\b(?:tell me|show me|list) (?:what(?:['’]s| is) in (?:it|(?:my|the) (?:cart|basket))|"
                               r"(?:the )?(?:items|contents)) and (?:the |their )?(?:item )?(?:total|subtotal)"
                               r"(?:[.?!, ]+(?:don['’]t|do not) check out)?[.?! ]*$", text)))


def item_summary(rows):
    # cart_rows has already checked quantity one, unique names and one currency.
    if not rows or any(not re.fullmatch(r"[\w .,'’()&+/-]{1,160}", r[2]) for r in rows):
        return
    total = sum(r[0] for r in rows)
    items = "\n".join(f"- {name} — {currency}{price:.2f}" for price,currency,name,_ in rows)
    return f"Your cart contains\n\n{items}\n\nItem subtotal **{rows[0][1]}{total:.2f}**."


def removal(rows, which):
    if not rows or len(rows)!=2 or rows[0][0]==rows[1][0] or which not in ('low','high'):
        return
    remove, keep = rows if which=='low' else reversed(rows)
    if re.fullmatch(r'[0-9]{1,8}',str(remove[3])) and remove[3]!=keep[3]:
        return int(remove[3]), keep[:3]
