"""Regression checks for public research routing, deadlines and evidence."""
from run_web_watch import tmp, chat_work
from app.services import web_research as reader, research_outcomes as o, task_queue as tq
from app.services import research_comparison as compare

spec = chat_work.classify("Spend an hour researching open source browser automation agents that work offline with local AI models")["web_watch"]
assert spec["duration"]==3600 and set(o.kind(spec))=={o.WEB,o.LOCAL,o.OFFLINE,o.OPEN}
assert not reader.parse("Research browser automation and click links for ten minutes")
assert not reader.parse("Research my browser automation passwords for an hour")
assert not tq._mentioned_paths("Research local/offline language models in org/tool-name and https://example.org/docs/test")
assert len(tq._mentioned_paths("Read /tmp/data.csv and ~/notes.txt"))==2
print("PASS public browser topic vs private operations, real paths vs project names")
assert not o.facts("Since opening the museum in 1894, we have grown our collection.")
assert o.FREE not in o.facts("Members: Free General Admission every day.")
assert o.FREE in o.facts("Free admission for local residents on Wednesdays.")
assert o.HOURS in o.facts("Monday to Friday: Open daily 9:00 AM to 5:00 PM")
assert o.HOURS not in o.facts("Monday late hours event from 9:00 AM to 9:00 PM")
assert o.OFFLINE not in o.facts("Alpha can run with local models via Ollama.")
assert o.OFFLINE not in o.facts("Alpha does not work offline.")
assert o.OFFLINE in o.facts("Alpha is an agent that runs fully offline.")
print("PASS reject unrelated dates, restricted offers, event hours and local-only evidence")
rows = [{"url":"https://a.org","outcomes":["Alpha is an open source browser automation agent that runs local models."]},
        {"url":"https://b.org","outcomes":["Beta is an agent that works offline."]}]
assert o.result(spec,rows)[0]
assert "Partial coverage." in reader.report(spec,rows,"Time budget reached.")
rows[0]["outcomes"]=["Alpha is an open source browser automation agent that runs fully offline with local models."]
assert not o.result(spec,rows)[0]
print("PASS separate tools cannot prove joint support")
q = {"research":"Museum opening hours and free admission days","urls":["https://a.org","https://b.org"]}
rows[0]["outcomes"]=["Monday to Friday: Open daily 9:00 AM to 5:00 PM","Free admission every Wednesday."]
missing,summary=o.result(q,rows)
assert missing and "2 of 4" in summary and "b.org" in summary
assert "Partial coverage." in compare.summary(dict(items=["One","Two"],criteria=["storage"]),[],"")
print("PASS outcome checks per site and missing comparison data")

assert o.HOURS in o.facts("Mon 11–5 Tue Closed Wed–Thu 11–5 Fri Closed Sat–Sun 11–5")
assert o.HOURS not in o.schedule_hits("Open daily 9am to 6pm","https://a.org/events/free-days")
assert o.HOURS not in o.facts("Free hours for residents Monday open 9am to 5pm")
assert o.FREE not in o.facts("Free admission for active military on Wednesdays.")
assert o.FREE not in o.facts("No free admission on Wednesdays.")
snapshot = [{"url":"https://a.org","read_at":1750000000,"outcomes":["We are open from 9am to 9pm today."]}]
gaps,answer = o.schedule([o.HOURS],snapshot,["https://a.org"])
assert gaps and "page checked 2025" in answer
assert not o.facts("Can this web automation agent run fully offline with Ollama?")
assert o.WEB not in o.facts("The agent has access control and can enable web search.")
assert o.result(dict(spec,focus="Ollama and offline support"),[
    dict(url="https://a.org",outcomes=["Alpha is an open source browser automation agent that runs fully offline with local models."])])[0]
assert o.result(spec,[dict(url="https://a.org",outcomes=["Alpha is an open source browser automation agent and Beta runs fully offline with local models."])])[0]
print("PASS weekly grids, snapshots, restrictions, mixed products and named focus")

import json,sqlite3
with sqlite3.connect(":memory:") as db:
    db.executescript("""
        CREATE TABLE web_watches(mission,samples);
        CREATE TABLE missions(id,plan_json,state);
        CREATE TABLE chat_work(mission,reply,session);
        CREATE TABLE messages(id,session_id);
        INSERT INTO chat_work VALUES(1,2,'abc');
        INSERT INTO messages VALUES(2,'abc');
    """)
    db.execute("INSERT INTO missions VALUES(1,?,'running')",(json.dumps(dict(web_watch=q)),))
    db.execute("INSERT INTO web_watches VALUES(1,?)",(json.dumps(snapshot),))
    assert reader.followup(db,'abc','Verify the findings') is None
    db.execute("UPDATE missions SET state='done'")
    assert reader.followup(db,'other','Verify the findings') is None
    assert "with gaps" in reader.followup(db,'abc','Verify the findings')
print("PASS recheck limited to completed research in current chat")

assert o.HOURS not in o.schedule_hits("The Artist’s Studio: Pattern Portals Daily (Closed Tuesdays) | 11:00–3:00","https://a.org/")
assert o.HOURS not in o.schedule_hits("Open daily, weekdays 10 a.m. – 2 p.m. and weekends 10 a.m. – 4 p.m.","https://a.org/plan-a-visit/shopping-and-dining")
assert o.HOURS not in o.schedule_hits("Open daily 9am to 6pm","https://a.org/families/play-area")
assert o.HOURS in o.schedule_hits("Open daily 9am to 6pm","https://a.org/plan-a-visit")
print("PASS facility hours cannot substitute for venue schedules")

url="https://a.org/calendar/day/2026-12-29"
day="December 29, 2026 Events loaded for Dec. 29, 2026 At 9:00AM Doors Open At 6:00PM Doors Close"
row={"url":url}
o.calendar(row,url,day.replace("29, 2026","28, 2026"))
assert "doors" not in row
o.calendar(row,url,day)
assert row["doors"]==["9:00AM Doors Open","6:00PM Doors Close"]
assert len(o.next_days(url,[]))==6 and not o.next_days(url,[row])
assert o.HOURS in o.schedule_hits("The museum is generally open every day from 9am to 5pm.", "https://a.org/landing/visit")
print("PASS FAQ schedules, date validation, paired doors, bounded calendar")
project={"url":"https://github.com/test/Alpha"}
d=dict(license="MIT license",readme=["Alpha is a browser automation agent for testing websites.",
   "Run this agent fully offline with Ollama on your computer."])
o.collect_project(project,d)
assert o.documented_workflow(o.kind(spec),[project])
assert not o.documented_workflow(o.kind(spec),[dict(project,project={})])
other={"url":"https://github.com/test/Beta"}
o.collect_project(other,d)
assert not other.get("project")
print("PASS identify one project with runtime limitations and license")
