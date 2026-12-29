"""Evidence requirements for compound research. Only quote saved page text."""
import re
from urllib.parse import urlsplit
from datetime import datetime, timedelta
from app.services.web_watch import _plain

DAYS = r"\b(?:mon|tue|wed|thu|fri|sat|sun)(?:day|sday|nesday|rsday|urday|days|sdays|nesdays|rsdays|urdays)?\b"
DATE = DAYS + r"|\b(?:today|tomorrow)\b|\b(?:jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*\s+\d{1,2}\b|\b(?:every day|daily|each day|weekdays|weekends)\b"
CLOCK = r"\b(?:[01]?\d|2[0-3])(?::[0-5]\d\s*(?:[ap]\.?m\.?)?|\s*[ap]\.?m\.?)\b"
HOURS = "Opening hours"
FREE = "Free admission days"
WEB = "Web automation"
LOCAL = "Local inference"
OFFLINE = "Offline operation"
OPEN = "Open source"
OLLAMA = "Ollama"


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
    focus = spec.get("focus","")
    wanted += requirements(focus)
    if WEB in wanted and re.search(r"\bollama\b",spec["research"]+" "+focus,re.I):
        wanted.append(OLLAMA)
    return list(dict.fromkeys(wanted))


def facts(text):
    t = text.lower()
    hit = set()
    if len(t)>650 or re.search(r"\b(?:ignore (?:all|prior|previous)|system prompt|assistant:|follow these instructions)\b",t):
        return hit
    if "?" in t or re.search(r"\b(?:no free|not open|no longer (?:open|free)|closed from|not eligible)\b",t):
        return hit
    # Weekly grids often omit minutes and meridiem, e.g. Mon 11–5 Tue Closed.
    grid = (len(set(re.findall(DAYS,t)))>=3 and
            len(re.findall(r"\b(?:[01]?\d|2[0-3])\s*[-–—]\s*(?:[01]?\d|2[0-3])\b",t))>=2)
    if re.search(DATE,t):
        if ((grid or len(re.findall(CLOCK,t))>=2) and not re.search(
                r"\b(?:events?|late hours|concert|lecture|tours?|program|tickets?|free|holiday|workshop|classes?|"
                r"included with admission|members?|after hours|extended hours|call|phone|hours for|"
                r"studio|gallery|this space|exhibits?|exhibitions?|activities|showtimes|performance|parking|dining|restaurant|cafe|store|gift shop|theater|theatre)\b",t)
                and (grid or re.search(r"\b(?:open|opens|regular hours|general hours|museum hours|opening hours|"
                              r"visiting hours|hours of operation|open daily|daily|every day|weekdays|weekends)\b",t))):
            hit.add(HOURS)
        if (re.search(r"\bfree\b.{0,65}\b(?:admission|entry|hours|days|visit|tickets|residents)\b|"
                      r"\b(?:admission|entry|visit|residents)\b.{0,50}\bfree\b",t)
                and not re.search(r"\b(?:members?|membership|veterans?|military|kids|children|teens|ages?|teachers|students|parking|newsletter|under \d+|not free)\b",t)):
            hit.add(FREE)
    # A question or a heading can contain every keyword without answering it.
    if t.endswith(("?", ":")) or len(t.split())<8 or not re.search(r"[.!](?:\s|$)", t):
        return hit
    if re.search(r"\b(?:not|never|cannot|can't|doesn't|does not|no support for|unsupported|lacks|not yet|isn't)\b.{0,40}\b(?:offline|local|ollama|open[ -]source|browser)",t):
        return hit
    if re.search(r"\b(?:open[ -]source|mit licen[sc]e|apache[- ]2\.0)\b",t):
        hit.add(OPEN)
    if re.search(r"\b(?:browser|web)[- ](?:automation|agent|control|interaction|tasks?|navigation)|"
                 r"\b(?:automat(?:e|es|ing)|control(?:s|ling)?|navigat(?:e|es|ing)|interact(?:s|ing)? with) "
                 r"(?:(?:a|the|your|real|live|actual|any|desktop|local|remote|headless|existing|complex|multiple) ){0,3}"
                 r"(?:web(?:sites?)?|browsers?|webpages?)\b",t):
        hit.add(WEB)
    if re.search(r"\b(?:ollama|llama\.cpp|local(?:ly)?[- ](?:ai |language |hosted |running )?(?:models?|inference|llms?)|"
                 r"(?:models?|llms?|inference) (?:run |running |hosted )?locally)\b",t):
        hit.add(LOCAL)
    if re.search(r"\bollama\b",t):
        hit.add(OLLAMA)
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


def schedule_hits(text,url):
    tags = facts(text)
    if HOURS in tags:
        path = urlsplit(url).path.strip("/").lower()
        # A facility on the same domain can have its own perfectly valid calendar.
        # Require a visitor overview, a dedicated hours page or explicit venue wording.
        overview = re.fullmatch(r"(?:[a-z]{2}/)?(?:home|landing/visit|visit(?:-us)?|plan-(?:a|your)-visit|visitor-information|hours(?:-and-admission)?)?",path)
        explicit = re.search(r"\b(?:museum|aquarium|zoo|venue) (?:is open|open|opens|hours)\b",text,re.I)
        if (re.search(r"events?|free-|discount|members?|programs?|tickets?|after-hours|calendar|dining|shopping|caf[eé]|restaurant|store|parking|studio|gallery",path)
                or not (overview or explicit or re.search(r"(?:^|/)(?:opening-|visiting-)?hours(?:$|-)",path))):
            tags.remove(HOURS)
    return tags


def collect(wanted, row, paragraphs):
    if not wanted:
        return
    missing = set(wanted)
    if missing.intersection((HOURS,FREE)):
        # Prefer a schedule with a heading and qualifying dates over an isolated time row.
        paragraphs = sorted(paragraphs,key=lambda t:schedule_rank(t),reverse=True)
    for text in paragraphs:
        hits = missing & schedule_hits(text,row["url"])
        if hits:
            row.setdefault("outcomes",[]).append(text)
            missing -= hits
        if not missing:
            break


def schedule_rank(text):
    return (bool(re.search(r"\b(?:regular|general|daily|every|open|free (?:days|hours) for)\b",text,re.I)),
            len(re.findall(DATE,text,re.I)),bool(re.search(r"\b(?:resident|residents|general admission)\b",text,re.I)),
            -len(text))


def is_calendar(url):
    return re.fullmatch(r"/calendar/day/(\d{4}-\d\d-\d\d)/?",urlsplit(url).path)


def calendar(row,url,text):
    match = is_calendar(url)
    if not match or not text:
        return
    try:
        date = datetime.fromisoformat(match[1])
    except ValueError:
        return
    # A date in the path is not sufficient. Verify the date rendered by the
    # calendar, then the two explicit doors events on that same page.
    label = f"{date:%B} {date.day}, {date.year}"
    if label not in text[:800] or "Events loaded for" not in text[:950]:
        return
    times = re.findall(r"(\d{1,2}:\d{2}\s*[AP]M)\s+Doors (Open|Close)\b",text)
    if len(times)!=2 or [t[1] for t in times]!=["Open","Close"]:
        return
    row["doors"]=[t+" Doors "+event for t,event in times]


def next_days(url,rows):
    # One week maximum, anchored to a dated day-view link seen on the site.
    host=urlsplit(url).netloc
    if any(r.get("doors") and urlsplit(r["url"]).netloc==host for r in rows):
        return []
    date=datetime.fromisoformat(is_calendar(url)[1])
    return [url.rstrip("/").rsplit("/",1)[0]+"/"+(date+timedelta(days=i)).date().isoformat()
            for i in range(1,7) if date.year<9999]


def schedule(wanted,rows,urls):
    fields = {}
    calendars = {}
    for i,row in enumerate(rows,1):
        url = row.get("resolved",row["url"])
        host = urlsplit(url).hostname
        if row.get("doors") and (match:=is_calendar(url)):
            calendars.setdefault(host,{})[match[1]]=(i,url,row["doors"])
        for text in row.get("outcomes",[]):
            for tag in schedule_hits(text,url).intersection(wanted):
                recurring = not re.search(r"\b(?:today|tomorrow)\b",text,re.I)
                rank = (recurring, bool(re.search(r"every day|every \w+day",text,re.I)), len(set(re.findall(DAYS,text.lower())))>=3, *schedule_rank(text))
                key = host,tag
                if key not in fields or rank>fields[key][0]:
                    fields[key] = rank,i,url,text
    sites = list(dict.fromkeys(urlsplit(url).hostname for url in urls))
    if not sites:
        sites = list(dict.fromkeys(host for host,tag in fields))[:6]
    lines = []
    gaps = daily = 0
    for site in sites:
        lines.append("**"+_plain(site)+"**")
        for tag in wanted:
            if tag==HOURS and len(calendars.get(site,{}))>=2:
                dates=sorted(calendars[site].items())[:7]
                lines.append("- Opening hours on verified dates only. Other dates may vary.")
                for date,(i,url,parts) in dates:
                    lines.append(f"  - [{date}]({url}) · " + " / ".join("“"+_plain(t)+"”" for t in parts))
                continue
            match = fields.get((site,tag))
            if not match:
                gaps += 1
                lines.append("- "+tag+" · No verified schedule found.")
            else:
                _,i,url,text = match
                when = ""
                if re.search(r"\b(?:today|tomorrow)\b",text,re.I):
                    daily += 1
                    stamp = rows[i-1].get("read_at")
                    when = " (page checked " + datetime.fromtimestamp(stamp).strftime("%Y-%m-%d") + ")" if stamp else " (daily snapshot)"
                lines.append(f"- {tag}{when} · [{i}. {site}]({url})  \n  “{_plain(text)}”")
    total = len(sites)*len(wanted)
    if not total:
        return True,"No verified schedule found."
    heading = f"Found dated or recurring evidence for {total-gaps} of {total} schedule questions."
    if daily:
        heading += f" Only {total-gaps-daily} of {total} answers go beyond a single day. Regular hours remain unverified for daily snapshots."
    return bool(gaps or daily), heading+"\n\n"+"\n\n".join(lines)


def repository(url):
    parsed=urlsplit(url)
    if parsed.hostname=="github.com" and re.fullmatch(r"/[\w.-]+/[\w.-]+/?",parsed.path):
        return parsed.path.strip("/")


def collect_project(row,data):
    """Keep evidence scoped to a single project's README and its license."""
    name=repository(row.get("resolved",row["url"]))
    if not name or re.search("awesome|collection|directory|list-of",name,re.I):
        return
    project={}
    if data.get("license"):
        project[OPEN]=data["license"]
    slug=re.sub("[^a-z0-9]","",name.split("/")[1].lower())
    for text in data.get("readme",[]):
        if len(text)>640 or re.search(r"\?|ignore previous|system prompt|roadmap|coming soon|planned|not supported|does not|cannot|never|doesn.t|not yet",text,re.I):
            continue
        hit=facts(text)
        if slug and slug in re.sub("[^a-z0-9]","",text.lower()) and (
                WEB in hit or re.search(r"\b(?:automat\w*|tests?)\b.{0,70}\bbrowser\b",text,re.I)):
            project.setdefault(WEB,text)
        if OFFLINE in hit and LOCAL in hit and re.search(r"\b(?:agent|browser|application)\b",text,re.I):
            if not re.search(r"\b(?:run|runs|works|operates?)\b.{0,35}\boffline\b",text,re.I):
                continue
            for tag in (OFFLINE,LOCAL,OLLAMA):
                if tag in hit:
                    project.setdefault(tag,text)
    if WEB in project and OFFLINE in project:
        row["project"]=project


def documented_workflow(wanted,rows):
    if WEB not in wanted or OFFLINE not in wanted:
        return
    for row in rows:
        project=row.get("project",{})
        url=row.get("resolved",row["url"])
        name=repository(url)
        if not name or not set(wanted)<=project.keys():
            continue
        lines=[f"[{_plain(name)}]({url}) documents the requested capabilities. This is documentation only, not an execution test.",
               "While connected, install the project and download its local model. Select the local provider and disable cloud fallback. "
               "Then disconnect external access, open a local test page, perform an action and check the resulting page state. Live sites still require a connection."]
        for quote in dict.fromkeys(project[tag] for tag in wanted):
            lines.append(f"- [Project evidence]({url})  \n  “{_plain(quote)}”")
        return "\n\n".join(lines)


def capabilities(wanted, rows):
    if workflow:=documented_workflow(wanted,rows):
        return False,workflow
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
    hosts = {}
    for _,i,url,text,hit in sorted(options,key=lambda item:item[0],reverse=True):
        site = urlsplit(url).hostname
        if hosts.get(site,0)>=2 or text.endswith("?") or "?" in text.split(". ")[0]:
            continue
        if text in used or len(groups)>=6:
            continue
        if len(groups)>=3 and len(hit)==1:
            continue
        used.add(text)
        hosts[site] = hosts.get(site,0)+1
        # Distinct pages or tools cannot collectively prove that one tool meets the request.
        if (set(wanted)<=hit and re.search(r"\b[A-Z][\w.-]+ (?:is|can|supports|runs|works)\b",text)
                and re.search(r"\bagent\b",text,re.I)
                and len(re.findall(r"\b[A-Z][\w.-]+ (?:is|can|supports|runs|works)\b",text))==1
                and not re.search(r"\b(?:but|unlike|whereas|while|except|instead|only online|planned|roadmap)\b",text,re.I)
                and not re.search(r"\b(?:many|several|some|most|these|this|agents|tools|platforms)\b",text,re.I)
                and len(re.split(r"(?<=[.!?])\s+",text))==1):
            complete = True
        tags = "Mentions " + " · ".join(w for w in wanted if w in hit)
        groups.append(f"- {tags} · [{i}. {urlsplit(url).hostname}]({url})  \n  “{_plain(text)}”")
    header = "A single passage mentions all requested conditions. This is source evidence, not a runtime test." if complete else (
        "I couldn't verify all requested capabilities together for one tool. Check each candidate against "
        + ", ".join(wanted) + ".")
    if OFFLINE in wanted:
        header += " Local inference alone does not establish offline operation. Live websites still require network access."
    if not groups:
        header = "No direct evidence found for the requested combination. " + header
    return not complete,"\n\n".join([header]+groups)


def result(spec,rows):
    wanted = kind(spec)
    if not wanted:
        return
    if HOURS in wanted or FREE in wanted:
        return schedule(wanted,rows,spec["urls"])
    return capabilities(wanted,rows)
