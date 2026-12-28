"""Offline audit of one real elapsed-time run. Never makes browser or model requests."""
import csv
import json
from pathlib import Path
import re
import sys
from urllib.parse import urlsplit


def audit(folder,final=False,chicago=False):
    rows = [json.loads(s) for s in (folder/"trace.jsonl").read_text(encoding="utf8").splitlines()]
    assert rows
    seeds = list(rows[0]["seeds"])
    searches = []
    hosts = {urlsplit(url).netloc for url in seeds}
    starts = rows[0].get("discovery_at",rows[0]["at"])
    assert starts<=rows[0]["at"]
    used, candidates, seen, active, reading, thinking, gap, followed, selected = {},{},set(),0,0,0,0,0,0
    previous = starts
    output = []
    def norm(url):
        return url.rstrip("/")
    for n,r in enumerate(rows,1):
        url = r["url"]
        if r.get("search"):
            search = r["search"]
            assert len(searches)<(2 if chicago else 8) and previous<=search["at"]<=r["at"]
            assert len(search["added"])<=3
            if chicago:
                assert set(re.findall("[a-z]+",search["query"])) <= {"museums","art","exhibitions","chicago"}
            for added in search["added"]:
                assert added not in seeds and urlsplit(added).scheme=="https"
                seeds.append(added)
                hosts.add(urlsplit(added).netloc)
            searches.append(search["query"])
        parts = urlsplit(url)
        assert parts.scheme=="https" and not parts.fragment and not parts.query and parts.netloc in hosts
        assert norm(url) not in seen and r["at"]>=previous and r["end"]>=r["at"]
        seen.add(norm(url))
        if r["parent"]:
            followed += 1
            assert r["parent"] in used and norm(url) in candidates[r["parent"]]
            parent = used[r["parent"]]
            if parent.get("next"):
                assert 1<=parent["next"]<=min(6,len(parent["links"]))
                selected += norm(parent["links"][parent["next"]-1][0])==norm(url)
        else:
            assert url in seeds
        started = r.get("search",{}).get("at",starts if n==1 else r["at"])
        active += r["end"]-started
        gap = max(gap,started-previous)
        previous = r["end"]
        if r.get("read_at"):
            assert r["at"]<=r["read_at"]<=r["end"]
            reading += r["read_at"]-r["at"]
        if r.get("decision_at"):
            assert r["read_at"]<=r["decision_at"]<=r["end"]
            thinking += r["end"]-r["decision_at"]
        if r.get("provider"):
            assert r["provider"]=="underkeel" and r["tokens"]>0
        if r.get("review")=="QUOTE":
            assert r["quote"] and r["quote"] in r["passage_text"]
            assert r["selected"]==r["passage"] and not r["next"]
        elif r.get("review") in ("INVALID","THIN","NO","no_overlap"):
            assert not r.get("quote") and not r.get("passage")
        if r.get("score"):
            assert r["passage_text"] and r.get("title")
        if r.get("resolved"):
            assert urlsplit(r["resolved"]).netloc == parts.netloc
            used[r["resolved"]] = r
        used[url] = r
        candidates[url] = {norm(pair[0]) for pair in r.get("links",[])}
        output.append([n,round(r["at"]-starts,2),round(r["end"]-starts,2),url,r["parent"],bool(r.get("read_at")),
                       r.get("score",0),r.get("provider",""),r.get("tokens",0),r.get("passage",0),r.get("next",0),r.get("selected",0),
                       r.get("resolved",""),round(r["end"]-r["decision_at"],2) if r.get("decision_at") else 0,
                       r.get("review","")])
    elapsed = previous-starts
    result = dict(attempts=len(rows),loaded=sum("read_at" in r for r in rows),
                  with_keyword_overlap=sum(bool(r.get("score")) for r in rows),linked=followed,
                  hosts=len({urlsplit(r["url"]).netloc for r in rows if r.get("read_at")}),
                  calls=sum(r.get("review_attempts",1) for r in rows if r.get("provider")),valid_passage_choices=sum(bool(r.get("passage")) and not r.get("review") for r in rows),
                  searches=searches,supporting_passages=sum(len(r.get("support",[])) for r in rows),
                  saved_passages=sum(bool(r.get("passage_text")) for r in rows),
                  model_selections_used=sum(bool(r.get("passage")) and not r.get("review")
                                            and r.get("selected")==r["passage"] for r in rows),
                  reviews=sum(r.get("review") in ("YES","NO","INVALID","THIN","QUOTE") for r in rows),
                  matched_quotes=sum(r.get("review")=="QUOTE" for r in rows),
                  insufficient=sum(r.get("review")=="THIN" for r in rows),
                  declined=sum(r.get("review")=="NO" for r in rows),
                  invalid=sum(r.get("review")=="INVALID" for r in rows),
                  endorsed=sum(r.get("review")=="YES" and bool(r.get("passage"))
                               and r["passage"]==r.get("selected") for r in rows),
                  link_preferences=sum(bool(r.get("next")) and not r.get("review") for r in rows),
                  endorsed_links=sum(bool(r.get("next")) and r.get("review")=="YES" for r in rows),
                  parent_choice_matches=selected,
                  tokens=sum(r.get("tokens",0) for r in rows),elapsed=round(elapsed,2),
                  active=round(active,2),reading=round(reading,2),model_step=round(thinking,2),max_gap=round(gap,2))
    print(json.dumps(result),flush=True)
    if final or chicago:
        terminal = json.loads((folder/"result.json").read_text(encoding="utf8"))
        assert terminal["state"]=="done" and terminal["count"]==len(rows)
        assert result["hosts"]>=2
        if final:
            assert terminal["elapsed"]>=3600 and elapsed>=3598 and active/elapsed>=.85 and gap<30
            assert followed>=10 and result["calls"]>=10
            if "https://" not in terminal["goal"]:
                vocab=set(re.findall("[a-z0-9]+",terminal["goal"].casefold()))
                assert len(set(searches))==len(searches)
                assert all(set(re.findall("[a-z0-9]+",q.casefold()))<=vocab for q in searches)
            else:
                assert not searches
        if chicago:
            assert terminal["goal"]=="Research museums and art exhibitions in Chicago for 6 minutes"
            assert 360<=terminal["elapsed"]<500 and result["calls"]>=2
            result["direct_sources"]=[r.get("resolved",r["url"]) for r in rows
                if any(re.search(r"\bmuseums\b",text,re.I) for text in [r.get("passage_text",""),*r.get("support",[])])]
            assert result["direct_sources"], "No saved passage containing museums"
        citations = re.findall(r"\]\((https://[^)]+)\)",terminal["reply"])
        assert citations and all(url in used and used[url].get("score") for url in citations)
        result.update(citations=len(citations),report_urls=citations,duration=round(terminal["elapsed"],2))
        with (folder/"pages.csv").open("w",encoding="utf8",newline="") as f:
            w = csv.writer(f)
            w.writerow("step start_s end_s url discovered_on loaded keyword_overlap provider tokens passage_choice link_choice saved_choice resolved_url model_seconds review".split())
            w.writerows(output)
        (folder/"audit.json").write_text(json.dumps(result,indent=2))
        print("PASS distinct pages, parent links, timing checks, local provider and report URLs")


if __name__=="__main__":
    audit(Path(sys.argv[1]),"--complete" in sys.argv,"--chicago" in sys.argv)
