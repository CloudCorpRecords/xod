"""Offline coverage and replay. No web, model, private account or timed run required."""
from pathlib import Path
import sys
import json
import re
sys.path.insert(0,str(Path(__file__).resolve().parents[2]))
from app.services import web_research as R


def fixture(i,text,review="QUOTE"):
    return dict(url=f"https://source{i}.example/page",score=3,title=f"Page {i}",passage=1,selected=1,
                passage_text=text,quote=text,review=review,read_at=1)


topic="portable batteries for camping trips with solar charging"
spec=dict(research=topic)
rows=[fixture(1,"Portable batteries can power a lantern on camping trips."),
      fixture(2,"A portable battery with solar charging needs direct sunlight."),
      fixture(3,"Solar charging for camping trips is offered in our camping store."),
      fixture(4,"The battery box includes solar panels. Use a nearby outlet for charging."),
      fixture(5,"Portable batteries with solar charging are useful for camping trips.","INVALID")]
answer=R.report(spec,rows,"Done.")
assert "No single verified excerpt" in answer
assert all((r["url"] in answer)==(n<2) for n,r in enumerate(rows))
rows.append(fixture(6,"Portable batteries with solar charging can power lights for camping trips."))
full=R.report(spec,rows,"Done.")
assert "No single verified excerpt" not in full and full.index(rows[-1]["url"])<full.index(rows[0]["url"])
assert len(R._connected_quotes(topic,rows[:1]))==1
one=R.report(spec,[rows[0],rows[2]],"Done.")
assert rows[0]["url"] in one and rows[2]["url"] not in one and "charging" in one
none=R.report(spec,[rows[2]],"Done.")
assert "no verified excerpt" in none and rows[2]["url"] not in none
assert not R._connected_quotes("portable batteries and torches for camping trips with solar charging",rows)
assert rows[2]["url"] in R.report(dict(spec,focus="camping store"),rows,"Done.")
joint=fixture(7,"A battery works on camping trips with solar charging.")
links=[fixture(8,"To compare portable batteries for camping trips, see our catalog."),
       fixture(9,"Choosing Portable Batteries and Accessories for Long Camping Trips")]
mixed=R.report(spec,rows[:2]+[joint]+links,"Done.")
assert "omits “portable”" in mixed and "separately" not in mixed and joint["url"] in mixed
assert all(link["url"] not in mixed for link in links)
print("PASS joint qualifiers, missing subject qualifier and rejection of title and navigation fragments")
print("PASS split evidence, singular nouns, distant words, weak sources, full match, focus and coordination")

if len(sys.argv)>1:
    folder=Path(sys.argv[1])
    original=json.loads((folder/"result.json").read_text(encoding="utf8"))
    rows=list(map(json.loads,(folder/"trace.jsonl").read_text(encoding="utf8").splitlines()))
    spec=R.parse(original["goal"])
    report=R.report(spec,rows,"Time budget reached.")
    def urls(text):
        return re.findall(r"\]\((https://[^)]+)\)",text)
    assert len(urls(report))>=1 and "No single verified excerpt" in report
    for url in urls(report):
        row=next(r for r in rows if r.get("resolved",r["url"])==url)
        assert row["review"]=="QUOTE" and row["quote"] in row["passage_text"]
        words=R.terms(row["quote"])
        assert words & {"agent","agents"}
        assert ({"local"}<=words and words & {"model","models"}) or ({"long","running"}<=words and words & {"task","tasks"})
    print("PASS offline replay",len(rows),"pages",len(urls(report)),"matching citations")
    print(report)
