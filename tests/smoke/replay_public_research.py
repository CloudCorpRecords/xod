"""Check the distinction between exact and related wording using persisted reads."""
from pathlib import Path
import sys,json,sqlite3
sys.path.insert(0,str(Path(__file__).resolve().parents[2]))
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"brain"))
from run_web_watch import tmp
from app.services import web_research as R
for folder in sys.argv[1:]:
    path=Path(folder)
    rows=[json.loads(line) for line in (path/"trace.jsonl").read_text(encoding="utf8").splitlines()]
    spec=dict(urls=[],research="museums and art exhibitions in Chicago",focus="exhibitions")
    db=sqlite3.connect(":memory:")
    db.executescript("""
    CREATE TABLE missions(id,plan_json);
    CREATE TABLE chat_work(session,mission,reply);
    CREATE TABLE web_watches(mission,samples);
    CREATE TABLE messages(id,session_id);
    INSERT INTO messages VALUES(1,'first');
    INSERT INTO chat_work VALUES('first',1,1);
    """)
    db.execute("INSERT INTO missions VALUES(1,?)",(json.dumps(dict(web_watch=spec)),))
    db.execute("INSERT INTO web_watches VALUES(1,?)",(json.dumps(rows),))
    question="What did you find about museums?"
    answer=R.followup(db,"first",question)
    assert not R.followup(db,"other",question)
    assert "No saved passage" not in answer
    exact=any("museums" in R.terms(p) for row in rows for p in R.excerpts(row))
    assert ("singular or plural" in answer) != exact
    urls=[r.get("resolved",r["url"]) for r in rows if "]("+r.get("resolved",r["url"])+")" in answer]
    assert urls
    if (path/"lookup.json").exists():
        live = json.loads((path/"lookup.json").read_text(encoding="utf8"))
        assert exact and set(live["sources"]) == set(urls)
    for url in urls:
        assert any(("museums" if exact else "museum") in R.terms(p) for row in rows if row.get("resolved",row["url"])==url for p in R.excerpts(row))
    print("PASS",path.name,"exact" if exact else "variant",len(urls),"evidence links and isolated chat")
    db.close()
