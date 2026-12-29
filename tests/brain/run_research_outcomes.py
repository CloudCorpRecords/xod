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
