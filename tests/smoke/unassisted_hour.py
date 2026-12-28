"""One hour of independent model and job tool decisions. Grade only after inference."""
import asyncio
import json
import time
from pathlib import Path
from continuous_shortlist import batch, rank


def policy(n):
    return [("Python", 3), ("Java", 2), ("Python", 4), ("Java", 3)][n // 24 % 4]


def listing(row):
    return dict(id=row["id"], title=row["stack"]+" Developer", workplace=row["mode"],
                location="United States", remote=row["mode"]=="remote",
                summary=f"Requires {row['years']} years of experience.", pay="$%dk per year" % row["pay"])


async def exercise(folder):
    from app.services import llm, storage, job_hunt, job_constraints, longform_context
    path = Path(folder)
    path.mkdir(exist_ok=False)
    sid = storage.create_session("Rolling shortlist")["id"]
    system = "Select one job per batch using the CURRENT criteria. Reply only with JSON containing integer choice."
    history = [{"role":"system", "content":system}]
    storage.add_message(sid, "user", system)
    raw, checked = [], []
    start = time.monotonic()
    n = 0
    while time.monotonic()-start < 3600:
        if (path/"stop").exists():
            raise RuntimeError("Operator stop")
        rows = batch(n)
        stack, years = policy(n)
        if n % 24 == 0:
            raw, checked = [], []
        query = f"Find the highest paying remote {stack} developer jobs requiring at most {years} years of experience"
        prompt = (f"Current criteria: {query}. Exclude other languages and onsite roles. "
                  "Break pay ties by fewer years then lower ID. "
                  "Your previous shortlist: " + ", ".join(x["id"] for x in raw) + "\n" +
                  "\n".join(f"{i}. {r['id']} {r['mode']} {r['stack']} {r['pay']}k {r['years']} years"
                            for i,r in enumerate(rows, 1)) +
                  "\nGive the best choice 1 to 4 or 0 if none qualify. JSON field: choice.")
        history.append(dict(role="user",content=prompt))
        packed = await longform_context.prepare_chat(sid,history,budget_tokens=440)
        assert packed[-1]["content"] == prompt
        before = time.monotonic()
        result = await asyncio.wait_for(llm.llm_service.chat_completion(
            messages=packed, task="work_check", temperature=0, think=False, json_object=True, max_tokens=32), 250)
        end = time.monotonic()
        assert result["_provider"] == "underkeel"
        try:
            pick = json.loads(result["content"]).get("choice")
        except (ValueError, AttributeError):
            pick = None
        if type(pick) is not int or not 0 <= pick <= 4:
            pick = None
        if pick:
            raw = sorted(raw + [rows[pick-1]],key=rank)[:5]
        history.append(dict(role="assistant", content=json.dumps({"choice":pick})))
        spec = job_hunt.understand(query)
        matcher = job_hunt.title_matcher(spec["role"],spec["aliases"])
        jobs = [listing(j) for j in rows]
        ranked, _ = job_constraints.apply([j for j in jobs if matcher(j["title"]) >= .85],query)
        checked, _ = job_constraints.apply(checked + ranked[:1], query)
        checked = checked[:5]
        record = dict(group=n, stack=stack, years=years, start=before-start, end=end-start,
                      raw=pick, tool=jobs.index(ranked[0])+1 if ranked else 0,
                      raw_top=[j["id"] for j in raw], tool_top=[j["id"] for j in checked],
                      compacted=len(packed)<len(history)-1, tokens=result["_usage"]["total_tokens"],
                      model=result["_model"])
        with (path/"trace.jsonl").open("a",encoding="utf8") as f:
            f.write(json.dumps(record)+"\n")
        print(n, round(end-start,2), pick, record["tool"], flush=True)
        n += 1
    print("Completed 3600s, pending independent audit", flush=True)
