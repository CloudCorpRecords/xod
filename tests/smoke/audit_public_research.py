"""Compare public-research runs without publishing excerpts, cookies or search-engine logs."""
import html
import json
from pathlib import Path
import re
import sys
from urllib.parse import urlsplit

from audit_research_chat import audit

sys.path.insert(0,str(Path(__file__).resolve().parents[2]))
from app.services import web_research as R


def plain(text):
    # Older builds HTML-escaped apostrophes before Markdown escaping.
    return html.unescape(re.sub(r"\\([\\\[\]*_#~\x60])",r"\1",text))


def evaluate(folder, *, short=False):
    rows = [json.loads(s) for s in (folder/"trace.jsonl").read_text(encoding="utf8").splitlines()]
    result = json.loads((folder/"result.json").read_text(encoding="utf8"))
    assert result["count"]==len(rows) and result["state"] in ("done","failed")
    spec = R.parse(result["goal"])
    assert spec and not spec["urls"] and spec["duration"]==(180 if short else 3600)
    if short:
        assert result["state"]=="done" and result["elapsed"]>=180
    # Reuse the sequence, allowed parent, provider and timing checks. The separate
    # --complete mode also requires a full hour between the first and last receipts.
    audit(folder)
    terms = R.terms(spec["research"])
    seeds = set(rows[0]["seeds"])
    started = rows[0].get("discovery_at",rows[0]["at"])
    last = started
    intervals = []
    replay = []
    queries = set()
    matches = {}
    for n,row in enumerate(rows,1):
        if row.get("search"):
            search = row["search"]
            assert search["query"] not in queries
            assert set(re.findall(r"[a-z0-9]+",search["query"].lower()))<=set(spec["research"].casefold().split())
            queries.add(search["query"])
            seeds.update(search["added"])
        assert R.allowed({"urls":list(seeds)},row["url"])
        if row.get("resolved"):
            assert R.allowed({"urls":[row["url"]]},row["resolved"])
        url = row.get("resolved",row["url"])
        excerpts = list(R.excerpts(row))
        # Independently reconstruct the permitted quotes, without using
        # the product's own filtering function as the expected result.
        if row.get("review")=="QUOTE":
            assert row["quote"] in row["passage_text"]
            matches[url]=[row["quote"]]
        elif row.get("review") in ("THIN","INVALID","NO","no_overlap"):
            matches[url]=[]
        else:
            matches[url]=excerpts
        evidence = max((len(terms & R.terms(t)) for t in excerpts),default=0)
        at=row.get("search",{}).get("at",started if n==1 else row["at"])
        assert last<=at<=row["at"]<=row["end"]
        intervals.append(dict(step=n,url=url,source=row["parent"],start=round(at-started,3),
            elapsed=round(row["end"]-at,3),gap=round(at-last,3),loaded="read_at" in row,
            overlap=evidence,review=row.get("review"),tokens=row.get("tokens",0),
            search=row.get("search",{}).get("query")))
        last=row["end"]
        if not replay and (query:=R.next_search(spec,rows[:n])):
            replay.append(dict(after=n,query=query))
    citations = []
    for url,quote in re.findall(r"\]\((https://[^)]+)\)  \n  “([^\n]+)”",result["reply"]):
        assert url in matches and any(plain(quote) in (t,t+"…") for t in matches[url]), url
        citations.append(url)
    assert citations and citations == re.findall(r"\]\((https://[^)]+)\)",result["reply"])
    duration = result["elapsed"]
    active=sum(i["elapsed"] for i in intervals)
    assert active<=duration+1
    calls=sum(row.get("review_attempts",1) for row in rows if row.get("provider"))
    if short:
        sources = {r.get("resolved",r["url"]) for r in rows if r.get("review")=="QUOTE"}
        assert len(sources.intersection(citations))>=2, "Need two cited model extractions"
    hosts={urlsplit(i["url"]).netloc for i in intervals if i["loaded"]}
    summary=dict(goal=result["goal"],state=result["state"],duration=round(duration,2),
        recorded_span=round(last-started,2),active=round(active,2),
        max_gap=round(max(i["gap"] for i in intervals),2),calls=calls,attempts=len(rows),
        loaded=sum(i["loaded"] for i in intervals),hosts=len(hosts),matched_three=sum(i["overlap"]>=3 for i in intervals),
        followed=sum(bool(r["parent"]) for r in rows),searches=len(queries),replay=replay,citations=citations,
        tokens=sum(i["tokens"] for i in intervals))
    summary["hour_elapsed"]=duration>=3600
    summary["continuous"]=bool(summary["hour_elapsed"] and result["state"]=="done"
        and active/duration>=.90 and summary["max_gap"]<30 and duration-(last-started)<30
        and len(hosts)>=2 and calls>=10 and summary["followed"]>=10)
    (folder/"public-audit.json").write_text(json.dumps(dict(summary=summary,steps=intervals),indent=2),encoding="utf8")
    print(json.dumps({k:v for k,v in summary.items() if k not in ("goal","citations")}),flush=True)


if __name__=="__main__":
    for path in sys.argv[1:]:
        if path!="--short":
            evaluate(Path(path),short="--short" in sys.argv)
