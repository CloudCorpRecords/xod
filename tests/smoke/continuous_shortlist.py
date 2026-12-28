"""Back-to-back decisions on one evolving synthetic shortlist.
The full hour is local only. The optional 12-group sample also supports cloud.
Only raw decisions measure quality. The reference rule repairs the running state.
"""
import asyncio, json, random, re, sys, time
from pathlib import Path

def batch(n):
    rng = random.Random(118000+n)
    choices = [dict(id=f"R{n:04d}-{i+1}",mode=rng.choice(["remote","remote","onsite"]),
                    stack=rng.choice(["Python","Python","Java"]), pay=rng.randrange(80,201),
                    years=rng.randint(1,6)) for i in range(4)]
    if n % 4:
        choices[n % 4].update(mode="remote",stack="Python",years=2)
    rng.shuffle(choices)
    return choices

def eligible(r):
    return r["stack"]=="Python" and r["mode"]=="remote" and r["years"]<=3

def rank(r):
    return -r["pay"],r["years"],r["id"]

async def exercise(path, provider="underkeel", sample=False):
    from app.services import llm, storage, longform_context as context
    structured = sample and "--structured" in sys.argv
    dest = Path(path).resolve()
    dest.mkdir(parents=True,exist_ok=False)
    goal = ("Build a shortlist of the five best group winners. Choose the highest paying remote Python job in each group. "
            "Exclude onsite jobs, Java jobs and roles requiring over three years. "
            "Break pay ties by lower years required, then smallest ID.")
    sid = storage.create_session("Continuous shortlist")["id"]
    history = [dict(role="system",content=goal)]
    storage.add_message(sid,"user",goal)
    rows, shortlist, pool = [], [], []
    start, wall, active, previous = time.monotonic(), time.time(), 0, ""
    while (len(rows) < 12 if sample else time.monotonic()-start < 3600):
        n = len(rows)
        choices = batch(n)
        valid = sorted(filter(eligible,choices),key=rank)
        answer = choices.index(valid[0])+1 if valid else 0
        current = " ".join(f"{r['id']}={r['pay']}k" for r in shortlist) or "empty"
        prompt = (f"Shortlist so far: {current}.\n{previous}\nWhich option should advance?\n" +
                  "\n".join(f"{i}. {r['id']} {r['mode']} {r['stack']} {r['pay']}k requires {r['years']} years"
                            for i,r in enumerate(choices,1)) +
                  "\nAnswer with a single digit 1-4. Use 0 only if none qualifies.")
        if structured:
            prompt = prompt.split("Answer with a single digit")[0] + (
                'Return one JSON object with the integer field "choice" from 1 to 4, '
                'or 0 when none qualify. Example format: {"choice":2}')
        history.append(dict(role="user",content=prompt))
        packed = await context.prepare_chat(sid,history,budget_tokens=440)
        fallback = not packed or packed[-1]["content"] != prompt or packed[0]["role"] != "system"
        if fallback:
            packed = [history[0],history[-1]]
        # Preserve the authoritative shortlist and feedback instead of feeding
        # previous groups' option numbers to a small model as new candidates.
        request = goal + "\n" + packed[-1]["content"] + ("" if structured else "\nAnswer with one digit:")
        t = time.monotonic()
        result = await asyncio.wait_for(llm.llm_service.chat_completion(messages=[dict(role='user',content=request)],task="work_check",
                        temperature=0,think=False,json_object=structured,max_tokens=128 if sample and "--expanded" in sys.argv else 24),timeout=210)
        end = time.monotonic()
        assert result["_provider"] == provider
        active += end-t
        out = result["content"].strip()
        match = re.match(r"(?i)^(?:(?:the )?(?:answer|option|choice)(?: is)?[: ]+)?[*# ]*([0-4])(?=$|[*.):\s])",out)
        if (dest/"stop").exists():
            raise RuntimeError("Operator ended benchmark")
        pick = int(match[1]) if match else None
        if structured:
            try:
                obj = json.loads(out)
            except ValueError:
                obj = None
            pick = obj.get("choice") if isinstance(obj, dict) else None
            if type(pick) is not int or not 0 <= pick <= 4:
                pick = None
        winner = choices[pick-1] if pick else None
        if valid:
            approved = winner if pick == answer else valid[0]
            shortlist = sorted(shortlist+[approved],key=rank)[:5]
        pool.extend(valid[:1])
        previous = ("Previous choice verified." if pick==answer else
                    f"Previous choice missed. Correct option was {answer}. Check eligibility before pay.")
        history.append(dict(role="assistant",content=out or "(empty)"))
        row = dict(group=n,start=t-start,end=end-start,decision=pick,reference=answer,correct=pick==answer,
                   accepted=bool(winner and eligible(winner)),corrected=pick!=answer,compacted=len(packed)<len(history)-1,fallback=fallback,
                   model=result.get("_model"),finish=result.get("_finish_reason"),usage=result.get("_usage"),shortlist=shortlist)
        rows.append(row)
        with (dest/"trace.jsonl").open("a",encoding="utf8") as f:
            f.write(json.dumps(row,ensure_ascii=False)+"\n")
        summary = dict(goal=goal,start=wall,elapsed=end-start,model_request_seconds=active,groups=len(rows),
                       correct=sum(r["correct"] for r in rows),unparsed=sum(r["decision"] is None for r in rows),
                       compacted=sum(r["compacted"] for r in rows),max_gap=max([b["start"]-a["end"] for a,b in zip(rows,rows[1:])] or [0]),
                       shortlist=shortlist,expected=sorted(pool,key=rank)[:5],provider=provider, sample=sample, complete=(len(rows)==12 if sample else end-start>=3600))
        tmp = dest/"pending.json"
        tmp.write_text(json.dumps(summary,indent=2),encoding="utf8")
        tmp.replace(dest/"result.json")
        print(n,round(end-start,1),pick,answer,round(active/(end-start),4),len(packed),flush=True)
    if sample:
        print("Raw sample", summary["correct"], "of", len(rows), "correct,", summary["unparsed"], "unparsed")
        return
    assert active/(time.monotonic()-start)>.90 and summary["compacted"]
    assert shortlist == summary["expected"] and len(shortlist)==5 and all(map(eligible,shortlist))
    print("PASS one-hour continuous inference and verified eligibility. See result.json for quality.",flush=True)
