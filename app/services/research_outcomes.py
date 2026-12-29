"""Evidence requirements for compound research. Only quote saved page text."""
import re
from urllib.parse import urlsplit
from app.services.web_watch import _plain

DAYS = r"\b(?:mon|tue|wed|thu|fri|sat|sun)(?:day|sday|nesday|rsday|urday|days|sdays|nesdays|rsdays|urdays)?\b"
DATE = DAYS + r"|\b(?:jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*\s+\d{1,2}\b|\b(?:every day|daily|each day|weekdays|weekends)\b"
CLOCK = r"\b(?:[01]?\d|2[0-3])(?::[0-5]\d\s*(?:[ap]\.?m\.?)?|\s*[ap]\.?m\.?)\b"
HOURS = "Opening hours"
FREE = "Free admission days"
WEB = "Web automation"
LOCAL = "Local inference"
OFFLINE = "Offline operation"
OPEN = "Open source"


def requirements(topic):
    t = topic.lower()
    wanted = []
    if re.search(r"\b(opening hours|hours of operation|visiting hours|open hours)\b",t):
        wanted.append(HOURS)
    if re.search(r"\bfree (?:admission|entry|days|hours)",t):
        wanted.append(FREE)
    if wanted:
        return wanted
    if "offline" in t and not re.search(r"\b(agents?|automation|llms?|models?)\b",t):
        return [OFFLINE]
    if not re.search(r"\b(agents?|automation|llms?|models?)\b",t):
        return []
    if re.search(r"\bopen[ -]source\b",t):
        wanted.append(OPEN)
    if re.search(r"\b(browser automation|web automation|automating web|automate web|web tasks)\b",t):
        wanted.append(WEB)
    if re.search(r"\blocal(?:ly)?\b",t):
        wanted.append(LOCAL)
    if re.search(r"\boffline\b",t):
        wanted.append(OFFLINE)
    return wanted if len(wanted)>=2 or OFFLINE in wanted else []


def kind(spec):
    if spec.get("comparison"):
        return []
    wanted = requirements(spec["research"])
    if not wanted:
        return []
    if not set(wanted).intersection((HOURS,FREE)) and not (WEB in wanted or OFFLINE in wanted):
        return []
    return list(dict.fromkeys(wanted+requirements(spec.get("focus",""))))


def facts(text):
    t = text.lower()
    hit = set()
    if len(t)>650 or re.search(r"\b(?:ignore (?:all|prior|previous)|system prompt|assistant:|follow these instructions)\b",t):
        return hit
    if re.search(DATE,t):
        if (len(re.findall(CLOCK,t))>=2 and not re.search(
                r"\b(?:event|late hours|concert|lecture|tour|program|last entry|included with admission|members.only|after hours|extended hours)\b",t)
                and re.search(r"\b(?:open|closed|hours|daily|every day|weekdays|weekends)\b|"+DAYS,t)):
            hit.add(HOURS)
        if (re.search(r"\bfree\b.{0,65}\b(?:admission|entry|hours|days|visit|tickets|residents)\b|"
                      r"\b(?:admission|entry|visit|residents)\b.{0,50}\bfree\b",t)
                and not re.search(r"\b(?:members?|membership|kids|children|teens|ages?|teachers|students|parking|newsletter|under \d+|not free)\b",t)):
            hit.add(FREE)
    if re.search(r"\b(?:not|never|cannot|can't|doesn't|does not|no support for|unsupported|lacks|not yet|isn't)\b.{0,40}\b(?:offline|local|ollama|open[ -]source|browser)",t):
        return hit
    if re.search(r"\b(?:open[ -]source|mit licen[sc]e|apache[- ]2\.0)\b",t):
        hit.add(OPEN)
    if re.search(r"\b(?:browser|web)[- ](?:automation|agent|control|interaction|tasks?|navigation)|"
                 r"\b(?:automate\w*|control\w*|navigat\w*|interact\w*)\b.{0,45}\b(?:web(?:sites?)?|browsers?|webpages?)\b",t):
        hit.add(WEB)
    if re.search(r"\b(?:ollama|llama\.cpp|local(?:ly)?[- ](?:ai |language |hosted |running )?(?:models?|inference|llms?)|"
                 r"(?:models?|llms?|inference) (?:run |running |hosted )?locally)\b",t):
        hit.add(LOCAL)
    if (re.search(r"\b(?:runs?|works?|operate\w*|mode|support\w*|execution|fully|completely|entirely|100%)\b.{0,24}\boffline\b|"
                  r"\boffline (?:mode|support|execution|operation|capabilit\w*)\b|\bwithout (?:an? )?internet (?:connection|access)",t)
            and not re.search(r"offline (?:data|training|dataset|evaluation|download)|requires? (?:an? )?(?:internet|cloud)",t)):
        hit.add(OFFLINE)
    return hit


def priority(wanted, text):
    if not wanted:
        return 0
    hits = set(wanted) & facts(text)
    return 12*len(hits)**2 + 18*(OFFLINE in hits)


def collect(wanted, row, paragraphs):
    if not wanted:
        return
    missing = set(wanted)
    for text in paragraphs:
        hits = missing & facts(text)
        if hits:
            row.setdefault("outcomes",[]).append(text)
            missing -= hits
        if not missing:
            break


def schedule(wanted,rows,urls,query=False):
    fields = {}
    for i,row in enumerate(rows,1):
        url = row.get("resolved",row["url"])
        host = urlsplit(url).hostname
        for text in row.get("outcomes",[]):
            for tag in facts(text).intersection(wanted):
                rank = (int(bool(re.search(r"/(?:visit|admission|hours|tickets|free)",url))),
                        int(bool(re.search(r"Illinois|resident|regular|general admission",text,re.I))),
                        -len(text))
                key = host,tag
                if key not in fields or rank>fields[key][0]:
                    fields[key] = rank,i,url,text
    sites = list(dict.fromkeys(urlsplit(url).hostname for url in urls))
    if not sites:
        sites = list(dict.fromkeys(host for host,tag in fields))[:6]
    lines = []
    gaps = 0
    for site in sites:
        lines.append("**"+_plain(site)+"**")
        for tag in wanted:
            match = fields.get((site,tag))
            if not match:
                gaps += 1
                lines.append("- "+tag+" · No verified schedule found.")
            else:
                _,i,url,text = match
                lines.append(f"- {tag} · [{i}. {site}]({url})  \n  “{_plain(text)}”")
    total = len(sites)*len(wanted)
    if not total:
        return True,"No verified schedule found."
    return bool(gaps),f"Found dated or recurring evidence for {total-gaps} of {total} schedule questions.\n\n"+"\n\n".join(lines)


def capabilities(wanted, rows):
    options = []
    for i,row in enumerate(rows,1):
        url = row.get("resolved",row["url"])
        for text in row.get("outcomes",[]):
            hit = set(wanted) & facts(text)
            if OFFLINE in hit and not re.search(r"\b(?:browser|web|agents?|automation|ollama|llms?)\b",text,re.I):
                hit.remove(OFFLINE)
            if not hit or (WEB in wanted and WEB not in hit and OFFLINE not in hit):
                continue
            score = (WEB in hit and OFFLINE in hit,WEB in hit and LOCAL in hit,len(hit),OFFLINE in hit,
                     WEB in hit, bool(re.search(r"agent|automation",text,re.I)))
            options.append((score,i,url,text,hit))
    groups,used = [],set()
    complete = False
    for _,i,url,text,hit in sorted(options,key=lambda item:item[0],reverse=True):
        if text in used or len(groups)>=6:
            continue
        if len(groups)>=3 and len(hit)==1:
            continue
        used.add(text)
        # Distinct pages or tools cannot collectively prove that one tool meets the request.
        if (set(wanted)<=hit and re.search(r"\b[A-Z][\w.-]+ (?:is|can|supports|runs|works)\b",text)
                and re.search(r"\bagent\b",text,re.I)
                and not re.search(r"\b(?:many|several|some|most|these|this|agents|tools|platforms)\b",text,re.I)
                and len(re.split(r"(?<=[.!?])\s+",text))==1):
            complete = True
        tags = " · ".join(w for w in wanted if w in hit)
        groups.append(f"- {tags} · [{i}. {urlsplit(url).hostname}]({url})  \n  “{_plain(text)}”")
    header = "A single passage mentions all requested conditions. This is source evidence, not a runtime test." if complete else (
        "I couldn't verify all requested capabilities together for one tool. Check each candidate against "
        + ", ".join(wanted) + ".")
    if OFFLINE in wanted:
        header += " Local inference alone does not establish offline operation. Live websites still require network access."
    return not complete,"\n\n".join([header]+groups)


def result(spec,rows):
    wanted = kind(spec)
    if not wanted:
        return
    if HOURS in wanted or FREE in wanted:
        return schedule(wanted,rows,spec["urls"])
    return capabilities(wanted,rows)
