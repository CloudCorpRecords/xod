"""Compare two named options using only passages XOD actually read."""
import re
from urllib.parse import urlsplit

from app.services.web_watch import _plain


def parse(topic):
    # Keep the user's words intact. Do not manufacture criteria or search
    # third-party text. Ambiguous requests stay on the ordinary chat path.
    match = re.fullmatch(
        r"(.{1,60}?) (?:vs\.?|versus|and|with|against|or) (.{1,60}?) "
        r"(?:on|for|in terms of|when it comes to) (.{2,180})", topic, re.I)
    if not match:
        return
    items = [match[1].strip(),match[2].strip()]
    criteria = [part.strip() for part in re.split(r"\s*,\s*(?:and )?|\s+and\s+",match[3],flags=re.I)]
    if not 1<=len(criteria)<=5:
        return
    if any(not re.fullmatch(r"[\w][\w +'-]{1,59}",s) or len(s.split())>6
           or re.search(r"\b(?:my|us|our|these|those|them|this|that|their|mine|previous|attached|here|"
                        r"versus|against|vs|and|then|instead|except|ignore|without|only|also)\b",s,re.I)
           for s in items+criteria):
        return
    if len({s.casefold() for s in items+criteria})!=len(items+criteria):
        return
    return dict(items=items,criteria=criteria)


def _mentions(item,text):
    return bool(re.search(r"(?<!\w)"+re.escape(item)+r"(?!\w)",text,re.I))


def _variants(token):
    forms = {token}
    if len(token)>=4 and token.isalpha() and not token.endswith(("ss","us","is","ics")):
        if token.endswith("ies"):
            forms.add(token[:-3]+"y")
        elif token.endswith("s"):
            forms.add(token[:-1])
        elif token.endswith("y") and token[-2] not in "aeiou":
            forms.add(token[:-1]+"ies")
        else:
            forms.add(token+"s")
    return forms


def _criterion(label,text,exact=False):
    tokens = set(re.findall(r"[\w]+",text.casefold()))
    wanted = set(re.findall(r"[\w]+",label.casefold()))-{"the","of","for","in","to","a"}
    return bool(wanted) and (wanted<=tokens if exact else all(_variants(w)&tokens for w in wanted))


def priority(gaps,url,label):
    """Prefer direct paths for unresolved features over generic publisher home pages."""
    parsed = urlsplit(url)
    destination = parsed.netloc+" "+parsed.path+" "+label
    docs = re.search(r"\b(?:docs?|documentation|reference|api|guide|manual)\b",destination,re.I)
    value = 0
    for name,feature in gaps:
        named = _mentions(name,destination)
        specific = _criterion(feature,destination)
        score = 10*named + 25*specific + 40*(named and specific) + 8*bool(docs and named)
        if not parsed.path.strip("/"):
            score -= 5
        value = max(value,score)
    return value


def substantial(text):
    # A list of link titles is not a description of how the option works.
    return (len(text)>=48 and len(re.findall(r"\w+",text))>=8
            and bool(re.search(r"[.!?](?:\s|$)|\w+\.\w+\(",text)))


def matches(config,url,text):
    """A source mentioning both options is not independent evidence for either."""
    if not substantial(text):
        return set()
    names = config["items"]
    present = [name for name in names if _mentions(name,text)]
    domain = (urlsplit(url).hostname or "").split(".")
    site = [name for name in names if name.casefold() in domain[:-1]]
    if len(present)>1 or len(site)>1:
        return set()
    if not present and not site:
        return set()
    name = (present or site)[0]
    hits = set()
    for sentence in re.split(r"(?<=[.!?])\s+|\n+",text):
        if not substantial(sentence):
            continue
        # Do not join a feature in one sentence to a different subject in the next.
        if name not in site and not _mentions(name,sentence):
            continue
        if re.search(r"\b(?:see (?:also|our|the|more)|click (?:here|to)|read (?:more|our|also)|"
                     r"related (?:posts|articles)|check out|comparison hub|learn more|how to (?:record|enable|use) |"
                     r"see [\w .-]+ vs\.? |visit (?:the|our)|table of contents)\b",sentence,re.I):
            continue
        for feature in config["criteria"]:
            if _criterion(feature,sentence):
                hits.add((name,feature))
    return hits


def passages(row):
    if row.get("passage_text"):
        yield row["passage_text"]
        yield from row.get("support",[])


def evidence(config,rows):
    sources = {}
    for n,row in enumerate(rows,1):
        url = row.get("resolved",row["url"])
        for excerpt in passages(row):
            for pair in matches(config,url,excerpt):
                host = urlsplit(url).hostname or ""
                rank = (row.get("review")!="NO",_mentions(pair[0],excerpt),
                        pair[0].casefold() in host.split(".")[:-1],
                        _criterion(pair[1],excerpt,exact=True),len(excerpt)<300,row.get("score",0))
                sites = sources.setdefault(pair,{})
                if host not in sites or rank>sites[host][0]:
                    sites[host] = (rank,n,url,excerpt)
    return {pair:sorted(sites.values(),key=lambda h:h[0],reverse=True) for pair,sites in sources.items()}


def matrix(config,rows):
    return {pair:hits[0] for pair,hits in evidence(config,rows).items()}


def missing(config,rows):
    covered = matrix(config,rows)
    return [(name,label) for label in config["criteria"] for name in config["items"]
            if (name,label) not in covered]


def query(config,rows):
    searches = [r["search"]["query"] for r in rows if r.get("search")]
    if len(searches)>=min(10,len(config["criteria"])*6):
        return
    gaps = missing(config,rows)
    for attempt in range(3):
        for name,label in gaps:
            variants = sorted(_variants(label.casefold())-{label.casefold()})
            targets = [f'"{name}" {label}',f'{name} "{label}"',
                       f'"{name}" "{variants[0] if variants else label}"']
            if targets[attempt] not in searches:
                return targets[attempt]


def summary(config,rows,reason):
    cells = evidence(config,rows)
    sections = []
    for label in config["criteria"]:
        sections.append("\n**"+_plain(label)+"**")
        for name in config["items"]:
            prefix = "- **"+_plain(name)+"**"
            hit = cells.get((name,label))
            if not hit:
                sections.append(prefix+" · No matching passage found.")
                continue
            rank,n,url,excerpt = hit[0]
            host = urlsplit(url).hostname
            via = " · matched by site name" if not rank[1] else ""
            if not _criterion(label,excerpt,exact=True):
                via += " · singular or plural wording"
            if not rank[0]:
                via += " · uncertain relevance"
            sections.append(f"{prefix} · [{n}. {host}]({url}){via}  \n  “{_plain(excerpt)}”")
            if len(hit)>1:
                others = [f"[{urlsplit(link).hostname}]({link})" for _,_,link,_ in hit[1:3]]
                sections[-1] += "  \n  Also mentioned by " + ", ".join(others)
    count = len(config["criteria"])*2
    heading = " vs. ".join(map(_plain,config["items"]))
    lines = [f"**{heading}**","",
             f"Found passages for {len(cells)} of {count} entries across {len(rows)} page attempts. "+reason,
             "These excerpts may describe third-party tools. A mention alone doesn’t confirm built-in support. "
             "A missing passage doesn’t establish that a feature is unavailable.",""]
    partial = len(cells)<count
    if partial:
        lines[0] = "Partial coverage. " + lines[0]
    return "\n".join(lines+sections+["","Ask “show research sources” for the full reading history."])
