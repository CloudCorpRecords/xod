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


def _criterion(label,text):
    tokens = set(re.findall(r"[\w]+",text.casefold()))
    wanted = set(re.findall(r"[\w]+",label.casefold()))-{"the","of","for","in","to","a"}
    return bool(wanted) and wanted<=tokens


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
    if not present:
        domain = (urlsplit(url).hostname or "").split(".")
        present = [name for name in names if name.casefold() in domain[:-1]]
    if len(present)!=1:
        return set()
    return {(present[0],feature) for feature in config["criteria"] if _criterion(feature,text)}


def passages(row):
    if row.get("passage_text"):
        yield row["passage_text"]
        yield from row.get("support",[])


def matrix(config,rows):
    best = {}
    for n,row in enumerate(rows,1):
        url = row.get("resolved",row["url"])
        for excerpt in passages(row):
            for pair in matches(config,url,excerpt):
                rank = (row.get("review")!="NO",_mentions(pair[0],excerpt),
                        len(excerpt)<300, row.get("score",0))
                if pair not in best or rank>best[pair][0]:
                    best[pair] = (rank,n,url,excerpt)
    return best


def missing(config,rows):
    covered = matrix(config,rows)
    return [(name,label) for label in config["criteria"] for name in config["items"]
            if (name,label) not in covered]


def query(config,rows):
    searches = [r["search"]["query"] for r in rows if r.get("search")]
    if len(searches)>=min(6,len(config["criteria"])*2):
        return
    for name,label in missing(config,rows):
        target = f'"{name}" {label}'
        if target not in searches:
            return target


def summary(config,rows,reason):
    cells = matrix(config,rows)
    sections = []
    for label in config["criteria"]:
        sections.append("**"+_plain(label)+"**")
        for name in config["items"]:
            prefix = "- **"+_plain(name)+"**"
            hit = cells.get((name,label))
            if not hit:
                sections.append(prefix+" · No matching passage found.")
                continue
            rank,n,url,excerpt = hit
            host = urlsplit(url).hostname
            via = " · matched by site name" if not rank[1] else ""
            if not rank[0]:
                via += " · uncertain relevance"
            sections.append(f"{prefix} · [{n}. {host}]({url}){via}  \n  “{_plain(excerpt)}”")
    count = len(config["criteria"])*2
    heading = " vs. ".join(map(_plain,config["items"]))
    lines = [f"**{heading}**","",
             f"Found passages for {len(cells)} of {count} comparisons across {len(rows)} page attempts. "+reason,
             "A missing passage doesn’t establish that a feature is unavailable.",""]
    return "\n".join(lines+sections+["","Ask “show research sources” for the full reading history."])
