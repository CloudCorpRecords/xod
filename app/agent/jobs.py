"""
Job hunting in chat: "find me FDE jobs", then "only remote ones", "apply to 2 and 5".

  find     services/job_hunt.py finds real, open postings on companies' own job boards and ranks
           them; the chat gets a jobs card (Apply / Open per row, filters) and a short answer
  narrow   follow-ups filter the last results without searching again (remote, a city, a company,
           seniority, "show more")
  apply    each application becomes a task in Tasks: Xod's browser opens the posting, fills the form
           from your job profile and résumé, and stops for your OK before it submits. If your
           profile is missing the basics, the job profile form opens first.
"""
import json
import logging
import re
from typing import Any, AsyncGenerator, Dict, List, Optional

from app.services import job_hunt, job_constraints

logger = logging.getLogger("xod.jobs")

MARK = "<!-- xod-jobs -->"
JOB_RE = re.compile(r"\b(jobs?|roles?|openings?|positions?|hiring|internships?|vacanc(y|ies)|gigs?)\b", re.I)
INTENT_RE = re.compile(r"\b(find|search|research|look|looking|lookign|any|show|get|hunt|list|who'?s hiring|open|apply|need|want|recommend|help me)\b", re.I)
NOT_JOBS_RE = re.compile(r"\b(background|cron|print|batch|build|ci|queued?|running|scheduled|steve|blow|odd|inside|nose|side)\s+jobs?\b|"
                         r"\bjobs? (queue|scheduler|runner|to be done)\b|\brole[- ]?play|\b(what|which) roles? (does|do|did|is|are)\b", re.I)
APPLY_RE = re.compile(r"\bapply\b", re.I)
NARROW_RE = re.compile(r"^\s*(and |ok(ay)? |now |just |please )*(only|just|show( me)?|filter|remote|hybrid|on-?site|in |near |at |not |except|excluding|without|no |more|all|reset|clear|"
                       r"hide|exclude|newest|latest|recent|senior|junior|entry|staff|top \d+|the best)\b", re.I)
REQUIRED = ("full_name", "email", "resume_path")
PROFILE_FIELDS = ("full_name", "email", "phone", "location", "linkedin", "github", "portfolio", "resume_path", "work_authorization",
                  "needs_sponsorship", "years_of_experience", "desired_salary", "willing_to_relocate", "short_bio", "common_answers")
# "just do all" / "fill it in for me": Xod fills the profile from your résumé and applies, instead of opening the form.
DO_ALL_RE = re.compile(r"\b(do (it |them |this |that )?all|do (it )?(all|everything) for me|do everything|just do it|you do it|go ahead|"
                       r"fill (it|them|this|everything|my (job )?profile|it all|the (form|profile))( (in|out))?( for me)?|"
                       r"(handle|take care of) (it|everything|the rest)|use my (resume|résumé|cv))\b", re.I)
_pending: List[str] = []           # the jobs waiting for a profile ("apply to 2 and 5" before it was filled in)


def _last_jobs_turn(messages: List[Dict[str, Any]]) -> bool:
    # A compacted client can send only the newest question. Use the actual
    # adjacent turn in this chat before trusting client-provided history.
    from app.services import activity, storage
    from contextlib import closing
    owner, turn = activity.origin.get(), activity.chat_turn.get()
    if turn and owner.startswith("chat:"):
        with closing(storage.get_db_connection()) as db:
            rows = db.execute("SELECT id, role, substr(content,-80) AS tail FROM messages "
                              "WHERE session_id=? ORDER BY rowid DESC LIMIT 2", (owner[5:],)).fetchall()
        return bool(len(rows)==2 and rows[0]["id"]==turn and rows[0]["role"]=="user"
                    and rows[1]["role"]=="assistant" and rows[1]["tail"].rstrip().endswith(MARK))
    for m in reversed(messages[:-1][-4:]):
        if m.get("role") == "assistant" and isinstance(m.get("content"), str):
            return MARK in m["content"]
    return False


_ROLE_QUESTION = "What kind of job should I apply for? For example, say “Apply for remote Python developer jobs.”"


_HISTORY_SUFFIX = (
    r"(?:[ ,]+(?:using|use|from) (?:what you know (?:about me )?from )?(?:my|our|previous|earlier|other) "
    r"(?:(?:previous|earlier|other|past) )?(?:chats|conversations))?[.!?]*"
)


def _launch(q):
    from app.services.job_context import FIT_SUFFIX
    return re.fullmatch(
        r"(?:(?:please|can you|could you|go|ahead and|start|just) )*"
        r"(?:(?:do|handle|prepare|draft|fill out|start) (?:my |some |the )?job applications|"
        r"(?:apply (?:to|for)|(?:prepare|draft) (?:my |some )?applications for) (?:some )?"
        r"(?:jobs|roles|positions)(?:" + FIT_SUFFIX + r")?)(?: for me)?"
        + _HISTORY_SUFFIX, q, re.I)


def _role_reply(text):
    """Trust only a fresh server-recorded clarification in the originating chat."""
    from app.services import activity
    owner = str(activity.origin.get() or "")
    turn = activity.chat_turn.get()
    if not owner.startswith("chat:") or not turn:
        return
    # A title on its own is enough after we asked. Don't reinterpret corrections,
    # commands or open questions as authorization to begin applications.
    title = re.sub(r"^(?:i(?:'m| am) looking for |i want |ideally )", "", text.rstrip(".!"), flags=re.I)
    if not re.fullmatch(r"[a-z][a-z0-9+# .-]{1,69}", title, re.I) or re.search(
            r"\b(?:no|not|never|stop|cancel|instead|avoid|only|except|without|or|and|ignore|"
            r"can|could|should|what|who|why|how|is|do|are|show|apply|prepare|draft|tell|find|list|send|delete|use)\b", title, re.I):
        return
    if not re.search(r"\b(?:jobs|roles|positions)(?: (?:in|near) [a-z -]+)?$", title, re.I):
        if not re.search(r"\b(?:developer|engineer|designer|manager|analyst|accountant|writer|"
                         r"teacher|assistant|nurse|technician|specialist|consultant|scientist|"
                         r"director|coordinator|architect|recruiter|mechanic|driver|intern|fde|swe)$", title, re.I):
            return
        title += " jobs"
    from contextlib import closing
    import time
    from app.services import storage
    with closing(storage.get_db_connection()) as db:
        rows = db.execute("SELECT id,role,substr(content,1,601) AS content,created_at FROM messages "
                          "WHERE session_id=? ORDER BY rowid DESC LIMIT 3", (owner[5:],)).fetchall()
    if len(rows) != 3:
        return
    current, question, original = rows
    if (current["id"] == turn and current["role"] == "user" and current["content"].strip() == text
            and question["role"] == "assistant" and question["content"].strip() == _ROLE_QUESTION
            and 0 <= time.time() - question["created_at"] < 1800
            and original["role"] == "user" and _launch(original["content"].strip())):
        return {"mode": "applications", "target": title, "request": original["content"].strip()}


def route(query: str, messages: List[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    q = (query or "").strip()
    if not q or len(q) > 600 or re.search(r"https?://", q):
        return None                   # "apply to … <url>" is a browser task, not a search
    from app.services import job_inspection
    if inspection := job_inspection.draft_route(q):
        return inspection
    if re.search(r"\b(?:do not|don['’]t|never|stop|avoid|without|not) (?:ever )?(?:apply|applying|submit|submitting|do it|do them|go ahead)\b", q, re.I):
        return None
    launch = _launch(q)
    targeted = re.fullmatch(
        r"(?:(?:please|can you|could you|go|ahead and|start|just) )*"
        r"(?:apply (?:to|for)|(?:prepare|draft) (?:my |some )?(?:job )?applications for) (?:some )?"
        r"([a-z][a-z0-9 +#-]{2,55} (?:jobs|roles|positions)(?: (?:in|near) [a-z -]{2,35}?)?)(?: for me)?"
        + _HISTORY_SUFFIX, q, re.I)
    if targeted and re.match(r"^(?:(?:the )?(?:top|first) |all (?:the )?(?:fully )?remote (?:jobs|roles)$)",targeted[1],re.I):
        targeted = None
    if launch or (targeted and not re.search(r"\b(?:not|never|except|without|or|and|don't)\b", q, re.I)):
        return {"mode": "applications", "target": targeted[1] if targeted else ""}
    reply = _role_reply(q)
    if reply:
        return reply
    follow = _last_jobs_turn(messages) and job_hunt.last()
    if follow and re.search(r"\b(?:check|inspect|review|compare|look at)\b.*\b(?:forms?|applications?|still open)\b", q, re.I):
        return None
    if follow and not APPLY_RE.search(q):
        intent = re.sub(r"^(?:(?:ok(?:ay)?|please|now|just|go ahead and)[, ]+)+","",q,flags=re.I)
        if NARROW_RE.search(intent) or job_constraints.limits(intent):
            if not (JOB_RE.search(intent) and INTENT_RE.search(intent) and job_hunt.understand(intent)["role"]):
                return {"mode":"narrow"}
    if follow and DO_ALL_RE.fullmatch(re.sub(r"^(?:(?:ok(?:ay)?|please|now|just)[, ]+)+","",q,flags=re.I).rstrip(" .!")):
        return {"mode": "do_all"}
    if follow and APPLY_RE.search(q):
        if re.search(r"^(?:what|when|why|how|where|who|which|should|could i|can i|do i|would i)\b", q, re.I):
            return None
        return {"mode": "apply"}
    if JOB_RE.search(q) and INTENT_RE.search(q) and not NOT_JOBS_RE.search(q):
        if job_hunt.understand(q)["role"]:
            return {"mode": "find"}
    return None


def profile_status() -> Dict[str, Any]:
    from app.services.browser_sandbox import load_user_profile
    import os
    p = load_user_profile()
    missing = [k for k in REQUIRED if not p.get(k)]
    if p.get("resume_path") and not os.path.isfile(os.path.expanduser(str(p["resume_path"]))):
        missing.append("resume_path")
    return {"ready": not missing, "missing": sorted(set(missing))}


def save_profile(changes: Dict[str, Any]) -> None:
    """Writes the job profile (a private file in Xod's data folder) with these fields changed."""
    import os
    from pathlib import Path
    from app.services.browser_sandbox import PROFILE_PATH
    p = Path(PROFILE_PATH)
    try:
        data = json.loads(p.read_text())
    except Exception:
        data = {"_note": "Your details for filling forms (job applications). Stays on this computer."}
    for k in PROFILE_FIELDS:
        if k in changes:
            v = changes[k]
            data[k] = v.strip()[:4000] if isinstance(v, str) else v
    p.write_text(json.dumps(data, indent=2))
    try:
        os.chmod(p, 0o600)
    except OSError:
        pass


async def fill_profile(save: bool) -> Dict[str, Any]:
    """Your profile filled in from your résumé and what Xod knows (services/job_autofill.py); saved when save=True."""
    from app.services import job_autofill
    from app.services.browser_sandbox import load_user_profile
    r = await job_autofill.autofill(load_user_profile())
    if save and r["fields"]:
        save_profile(r["fields"])
    return r


NEED = {"full_name": "your name", "email": "your email", "resume_path": "your résumé"}


# ---------------------------------------------------------------- narrowing

def narrow(result: Dict[str, Any], q: str) -> Dict[str, Any]:
    original = result.get("all_jobs",result.get("jobs")) or []
    reset = re.fullmatch(r"(?:please )?(?:show (?:me )?all(?: (?:jobs|roles|results))?|all|everything|reset|clear (?:the )?filters?)[.!]?",q.strip(),re.I)
    saved = {} if reset else result.get("filters",{})
    jobs = list(original)
    if "ids" in saved:
        by_id = {j.get("id"):j for j in original}
        jobs = [by_id[key] for key in saved["ids"] if key in by_id]
    low = q.lower()
    notes = list(saved.get("notes",result.get("initial_notes",result.get("narrowed") or [])))
    if re.search(r"\bhybrid\b", low):
        jobs = [j for j in jobs if "hybrid" in (j.get("location") or "").lower() or "hybrid" in (j.get("summary") or "").lower()[:300]]
        notes.append("hybrid")
    m = re.search(r"\b(?:in|near|around)\s+([A-Za-z][A-Za-z .'-]{1,30})", q)
    if m and m.group(1).strip().lower() not in ("the", "a", "an"):
        place = m.group(1).strip().lower()
        jobs = [j for j in jobs if place in (j.get("location") or "").lower()]
        notes.append(f"in {m.group(1).strip()}")
    m = re.search(r"\b(?:not at|except(?: at)?|excluding|but not)\s+([A-Za-z][\w.&' -]{1,30})", q, re.I)
    if m:
        co = m.group(1).strip().lower()
        jobs = [j for j in jobs if co not in j["company"].lower()]
        notes.append(f"not at {m.group(1).strip()}")
    m = None if m else re.search(r"\bat\s+([A-Z][\w.&' -]{1,30})", q)
    if m:
        co = m.group(1).strip().lower()
        jobs = [j for j in jobs if co in j["company"].lower()]
        notes.append(f"at {m.group(1).strip()}")
    for word in ("senior", "staff", "junior", "entry", "lead", "principal"):
        if re.search(rf"\b(only |just )?{word}\b", low) and not re.search(rf"\b(no|without|hide|exclude)\s+{word}", low):
            jobs = [j for j in jobs if word in j["title"].lower()]
            notes.append(word)
    m = re.search(r"\b(?:no|without|hide|exclude)\s+(senior|staff|manager|managers|lead|head|director|principal)s?\b", low)
    if m:
        w = m.group(1).rstrip("s")
        jobs = [j for j in jobs if w not in j["title"].lower()]
        notes.append(f"no {w} roles")
    if re.search(r"\b(newest|latest|recent|new ones)\b", low):
        jobs = sorted(jobs, key=lambda j: j.get("age_days") if j.get("age_days") is not None else 999)
        notes.append("newest first")
    # Persist the rows that pass the non-numeric filters. A relaxed salary
    # or experience limit can then restore a role without another web request.
    jobs, other = job_constraints.apply(jobs,q,rules={})
    notes = list(dict.fromkeys(notes + other))
    rules = job_constraints.limits(q,saved.get("limits"))
    filters = {"notes":notes,"limits":rules}
    if all(j.get("id") for j in jobs):
        filters["ids"] = [j["id"] for j in jobs]
    jobs, constraints = job_constraints.apply(jobs,"",rules=rules)
    return {**result, "jobs": jobs, "companies": len({j.get("company") for j in jobs}),
            "initial_notes":result.get("initial_notes",result.get("narrowed") or []),
            "all_jobs":original, "filters":filters, "narrowed":list(dict.fromkeys(notes + constraints))}


def pick(result: Dict[str, Any], q: str) -> List[Dict[str, Any]]:
    """'apply to 2 and 5' / 'the OpenAI Paris one' / 'the top 3' / 'all the remote ones'."""
    jobs = result.get("jobs") or []
    low = q.lower()
    # Amounts, dates and experience limits are not row numbers. Require
    # the entire selection to be understood before dispatching anything.
    selection = re.sub(r"^(?:(?:ok(?:ay)?|please|can you|could you|go ahead and)[, ]+)*"
                       r"apply(?: to| for)?\s+","",low).strip(" .!?")
    if " if " in selection:
        target, _, condition = selection.partition(" if ")
        target = target.removesuffix(" only").rstrip(" ,")
        if not re.fullmatch(r"(?:(?:the )?(?:top|first) (?:\d+|one|two|three|four|five)|#?\d+|all)",target):
            return []
        chosen = pick(result,"apply to "+target)
        return chosen if chosen and job_constraints.meets_condition(chosen,condition) else []
    omit = re.fullmatch(r"all(?: of them| of these)? (?:except|excluding) (?:the ones at |at )?(.+)",selection)
    if omit:
        company = omit[1].strip()
        if company and any(j["company"].lower()==company for j in jobs[:10]):
            return [j for j in jobs[:10] if j["company"].lower()!=company]
        if re.fullmatch(r"#?\d{1,2}",company) and 1<=int(company.lstrip("#"))<=min(len(jobs),10):
            return [j for i,j in enumerate(jobs[:10],1) if i!=int(company.lstrip("#"))]
        return []
    if re.fullmatch(r"all (?:the )?(?:fully )?remote (?:ones|roles|jobs)",selection):
        return [j for j in jobs[:10] if job_constraints.remote(j)]
    top = re.fullmatch(r"(?:the )?(?:top|first) (\d{1,2}|one|two|three|four|five)(?: (?:ones|jobs|roles))?",selection)
    if top:
        limit = int(top[1]) if top[1].isdigit() else ["","one","two","three","four","five"].index(top[1])
        return jobs[:limit] if 0 < limit <= min(60,len(jobs)) else []
    if re.fullmatch(r"all(?: of them| these| of these| the jobs| the roles)?|everyone|every one|them all",selection):
        return jobs[:10]
    if re.fullmatch(r"(?:jobs?|roles?|numbers?)? *#?\d{1,3}(?:\s*(?:,\s*(?:and )?|and |&\s*)#?\d{1,3})*",selection):
        nums = list(map(int,re.findall(r"\d+",selection)))
        if len(set(nums))!=len(nums) or not all(1<=n<=min(60,len(jobs)) for n in nums):
            return []
        return [jobs[n-1] for n in nums]
    if re.search(r"\d|\$|\b(?:except|not|only|unless|exclude|excluding|without|skip|all|if|paying|salary)\b",selection):
        return []
    hits = []
    for j in jobs:
        co = j["company"].lower()
        if co and re.search(rf"\b{re.escape(co)}\b", low):
            words = [w for w in re.findall(r"[a-z]{3,}", low) if w not in co and w not in ("apply", "the", "one", "role", "job", "for", "and", "please", "that")]
            place = (j.get("location") or "").lower() + " " + j["title"].lower()
            if not words or any(w in place for w in words):
                hits.append(j)
    return hits[:10]


# ---------------------------------------------------------------- answers

def _age(d: Optional[float]) -> str:
    if d is None:
        return ""
    return "today" if d < 1 else "yesterday" if d < 2 else f"{int(d)}d ago" if d < 60 else f"{int(d / 30)}mo ago"


def _table(jobs: List[Dict[str, Any]], n: int = 12) -> str:
    rows = ["| # | Company | Role | Where | Posted | Pay |", "|---|---|---|---|---|---|"]
    for i, j in enumerate(jobs[:n], 1):
        wp = j.get("workplace") or ("Remote" if j.get("remote") else "")
        where = (j.get("location") or "").replace("|", "/")[:40] + (f" · {wp.lower()}" if wp and wp.lower() not in (j.get("location") or "").lower() else "")
        rows.append(f"| {i} | {j['company']} | [{j['title'][:70].replace('|', '/')}]({j['url']}) | {where} | {_age(j.get('age_days'))} | {(j.get('pay') or '')[:40].replace('|', '/')} |")
    return "\n".join(rows)


def _card(result: Dict[str, Any]) -> Dict[str, Any]:
    keep = ("id", "company", "title", "location", "remote", "workplace", "age_days", "pay", "url", "apply_url", "department", "provider", "fit", "score", "practice")
    return {"type": "jobs", "role": result["spec"]["role"], "acronym": result["spec"].get("acronym"), "spec": result["spec"],
            "boards_checked": result.get("boards_checked"), "companies": result.get("companies"), "narrowed": result.get("narrowed") or [],
            "jobs": [{k: j.get(k) for k in keep} for j in (result.get("jobs") or [])[:60]], "others": result.get("others") or [],
            "profile": profile_status()}


async def stream(query: str, messages: List[Dict[str, Any]], decision: Dict[str, Any], execute_tool,
                 spoken: bool = False) -> AsyncGenerator[Dict[str, Any], None]:
    mode = decision["mode"]
    original_request = decision.get("request") or query
    if mode == "checked":
        from app.services import job_inspection
        result = job_hunt.last() or {}
        chosen = job_inspection.resolve(result, decision.get("targets", []))
        if not chosen:
            yield {"type":"content","content":decision.get("error") or
                   "The job list changed. Check the forms again before preparing drafts."}
            yield {"type":"done"}
            return
        chosen = [dict(job, _checked_session=job_hunt._session()) for job in chosen]
        async for ev in _do_all(result, selected=chosen, request="Draft applications. " + query):
            yield ev
        return
    if mode == "applications":
        import asyncio
        from app.services import job_context
        target = decision.get("target") or await asyncio.to_thread(job_context.target, query)
        if not target:
            yield {"type": "content", "content": _ROLE_QUESTION}
            yield {"type": "done"}
            return
        query = "Find " + target
    if mode in ("find", "applications"):
        spec = job_hunt.understand(query)
        expanded = f" ({spec['acronym']})" if spec.get("acronym") else ""
        yield {"type": "plan", "title": f"Finding {spec['role']}{expanded} jobs", "steps": [
            {"id": 1, "title": "Find companies hiring for it", "tools": ["web_search"], "status": "in_progress"},
            {"id": 2, "title": "Check their live job boards", "tools": ["job_boards"], "status": "pending"},
            {"id": 3, "title": "Rank them for you", "tools": [], "status": "pending"}]}
        progress: List[str] = []

        async def on_progress(text: str):
            progress.append(text)

        async def search(q: str):
            return await execute_tool("web_search", {"query": q, "count": 10})

        yield {"type": "status", "content": f"Looking for companies hiring {spec['role']}s…"}
        yield {"type": "tool_call", "name": "job_boards", "args": {"role": spec["role"], "location": spec.get("location") or None,
                                                                 "remote": spec.get("remote") or None}, "id": "jobs_1"}
        result = await job_hunt.hunt(query, search, on_progress)
        if mode == "applications":
            # A draft request may include additional constraints. Do not let
            # a later filter restore roles omitted by the original instruction.
            matches, constraints = job_constraints.apply(result["jobs"], original_request)
            if constraints:
                result = {k:v for k,v in result.items() if k not in ("all_jobs","filters","initial_notes")}
                result = {**result, "jobs": matches, "narrowed": constraints,
                          "companies": len({j.get("company") for j in matches})}
                job_hunt.save_view(result)
        if result.get("narrowed"):
            yield {"type": "content", "content": "Filters applied — " + ", ".join(result["narrowed"]) +
                   ". I excluded listings without enough evidence.\n\n"}
        yield {"type": "plan_step", "step_id": 1, "status": "completed"}
        yield {"type": "plan_step", "step_id": 2, "status": "completed"}
        yield {"type": "tool_result", "name": "job_boards", "id": "jobs_1",
               "summary": f"{len(result['jobs'])} open roles at {result.get('companies', 0)} companies ({result.get('boards_checked', 0)} boards checked)",
               "data": {"success": True, "count": len(result["jobs"])}}
        yield {"type": "plan_step", "step_id": 3, "status": "completed"}
        if mode == "applications" and result.get("jobs"):
            # Ranking treats preferences as soft signals. For draft applications
            # enforce the requested location, work arrangement and seniority.
            score = job_hunt.title_matcher(spec["role"], spec.get("aliases", []))
            chosen, seen = [], set()
            for row in result["jobs"]:
                link = row.get("apply_url") or row.get("url") or ""
                if (not link.startswith("https://") or link in seen or row.get("practice") or score(row.get("title")) < .85
                        or (spec.get("remote") and not job_constraints.remote(row))
                        or (spec.get("location") and not re.search(
                            rf"(?<!\w){re.escape(spec['location'])}(?!\w)", row.get("location") or "", re.I))
                        or (spec.get("seniority") and spec["seniority"] not in row["title"].lower())):
                    continue
                seen.add(link)
                chosen.append(row)
                if len(chosen) == 3:
                    break
            if chosen:
                yield _card(result)
                yield {"type": "status", "content": f"Preparing {len(chosen)} matching drafts for review."}
                async for ev in _do_all(result, selected=chosen, request=original_request):
                    yield ev
                return
        async for ev in _present(result, spoken, first=True):
            yield ev
        return

    result = job_hunt.last() or {}
    if mode == "narrow":
        narrowed = narrow(result, query)
        job_hunt.save_view(narrowed)
        async for ev in _present(narrowed, spoken):
            yield ev
        return

    if mode == "do_all":
        async for ev in _do_all(result):
            yield ev
        return

    # apply
    chosen = pick(result, query)
    if not chosen:
        if " if " in query.lower():
            yield {"type":"content","content":"I couldn't verify that every selected role meets that condition. "
                   "I left the list unchanged and started no applications.\n\n" + MARK}
            yield {"type":"done"}
            return
        yield {"type": "content", "content": "Which ones? Say the numbers from the list (\"apply to 1 and 4\"), a company (\"the OpenAI Paris one\"), "
                                             "or \"the top 3\". Or press **Apply** on a row in the card.\n\n" + MARK}
        yield {"type": "done"}
        return
    status = profile_status()
    if not status["ready"]:
        # Look for the résumé first, so the form opens filled in for a check instead of empty.
        yield {"type": "status", "content": "Looking for your résumé to fill in your job profile…"}
        r = await fill_profile(save=False)
        ids = [j["id"] for j in chosen]
        if result.get("search_id"):
            job_hunt.set_pending(result, ids)
        else:
            _pending[:] = ids
        yield {"type": "job_profile_needed", "missing": status["missing"], "ids": ids, "suggested": r["fields"],
               "from": r["from"], "choices": r["choices"], "note": r.get("note")}
        s = "s" if len(chosen) != 1 else ""
        if r["fields"]:
            msg = (f"{r['note']} I opened **your job profile** with it filled in: check it and press **Save and apply**, "
                   f"or just say **\"do it all\"** and I'll save it and start the {len(chosen)} application{s}.")
        else:
            msg = (f"Before I apply I need {', '.join(NEED.get(m, m) for m in status['missing'])}. {r.get('note') or ''} I opened **your job profile**: "
                   f"fill it in (it stays on this computer) and I'll start the {len(chosen)} application{s} right after.")
        yield {"type": "content", "content": msg + "\n\n" + MARK}
        yield {"type": "done"}
        return
    yield {"type": "status", "content": f"Writing answers for {'each job' if len(chosen) > 1 else 'this job'} from your résumé…"}
    tasks = await apply(chosen)
    lines = [_task_heading(tasks) + ":"]
    lines += [_line(t) for t in tasks]
    lines.append("\nFor each one, my browser opens the posting, fills the form from your profile and résumé, and **stops for your OK before submitting**. "
                 "Questions it can't answer from your profile come to you there too.")
    yield {"type": "jobs_applied", "tasks": tasks}
    yield {"type": "content", "content": "\n".join(lines) + "\n\n" + MARK}
    yield {"type": "done"}


def _line(t: Dict[str, Any]) -> str:
    """A started application, with the first words of the answer written for it."""
    why = (t.get("answers") or {}).get("why_company") or ""
    return f"- **{t['company']}**: {t['title']}" + (f"  \n  _\"{why[:150].rsplit(' ', 1)[0]}…\"_" if why else "")


def _draft_only(request):
    return bool(re.match(r"^(?:(?:please|can you|could you|go|ahead and|start|just) )*(?:prepare|draft)\b", request, re.I))


async def _do_all(result: Dict[str, Any], *, selected=None, request="") -> AsyncGenerator[Dict[str, Any], None]:
    """"Just do all": fill in the profile from the résumé, save it, and apply to the jobs waiting for it (or the list shown)."""
    jobs = result.get("jobs") or []
    pending = result.get("pending_ids", []) if result.get("search_id") else _pending
    waiting = [] if selected is not None else [j for j in jobs if j.get("id") in set(pending)]
    if selected is None and pending and len(waiting) != len(set(pending)):
        yield {"type":"content","content":"The selected roles changed. Please choose again from the current list."}
        yield {"type":"done"}
        return
    chosen = selected if selected is not None else waiting or jobs[:10]
    if selected is not None and _draft_only(request):
        import asyncio
        from app.services import job_context
        from app.services.browser_sandbox import load_user_profile
        from app.services import job_inspection
        checked = bool(chosen and chosen[0].get("_checked_session"))
        profile = load_user_profile()
        extra, _ = await asyncio.to_thread(job_context.collect, profile, request)
        missing = [k.replace("_", " ") for k in ("full_name", "email") if not (profile.get(k) or extra.get(k))]
        if missing:
            message = "Please add your " + " and ".join(missing) + " so I can prepare the drafts."
            if checked:
                message = job_inspection.MISSING + message
                if not job_context._CHAT.search(request):
                    message += " If you’ve shared those details before, repeat your draft request with “using my earlier chats”."
        else:
            tasks = await apply(chosen, request=request)
            yield {"type": "jobs_applied", "tasks": tasks}
            if tasks:
                heading = _task_heading(tasks) if any(t.get("reused") for t in tasks) else "Queued these drafts in Tasks."
                message = "\n".join([heading, *map(_line, tasks),
                                     "Answer questions in each task. New drafts stop before uploads and submission."])
            else:
                message = "No drafts started."
            if len(tasks) < len({j.get("apply_url") or j.get("url") for j in chosen}):
                message += " The list changed. Check the remaining forms again before drafting."
        # A draft receipt is not a fresh search card. A later "go ahead"
        # must not widen this selection to other jobs from the search.
        yield {"type": "content", "content": message if checked else message + "\n\n" + MARK}
        yield {"type": "done"}
        return
    yield {"type": "plan", "title": "Doing it all", "steps": [
        {"id": 1, "title": "Find your résumé and fill in your profile", "tools": ["job_profile"], "status": "in_progress"},
        {"id": 2, "title": f"Start {len(chosen)} application{'s' if len(chosen) != 1 else ''}", "tools": [], "status": "pending"}]}
    status = profile_status()
    r: Dict[str, Any] = {"fields": {}, "from": {}, "choices": []}
    if not status["ready"] or (not waiting and selected is None):
        yield {"type": "tool_call", "name": "job_profile", "args": {"from": "your résumé"}, "id": "jobs_fill"}
        r = await fill_profile(save=True)
        extra = {}
        if request:
            from app.services import job_context
            from app.services.browser_sandbox import load_user_profile
            import asyncio
            extra, sources = await asyncio.to_thread(job_context.collect, load_user_profile(), request)
            if extra:
                # A request to use past chats is not a request to permanently
                # copy those details into the profile used by unrelated sites.
                r["fields"].update(extra)
                r["from"].update(sources)
                r["note"] = "Found missing details for these applications in earlier chats."
        yield {"type": "tool_result", "name": "job_profile", "id": "jobs_fill", "summary": r.get("note") or "",
               "data": {"success": bool(r["fields"]), "filled": sorted(r["fields"])}}
        status = profile_status()
        if extra:
            missing = [k for k in status["missing"] if k not in extra]
            status = {"ready": not missing, "missing": missing}
    yield {"type": "plan_step", "step_id": 1, "status": "completed" if status["ready"] else "failed"}
    if not status["ready"]:
        yield {"type": "job_profile_needed", "missing": status["missing"], "ids": [j["id"] for j in chosen], "suggested": r["fields"] if request else {},
               "from": r["from"], "choices": r["choices"], "note": r.get("note")}
        yield {"type": "content", "content": f"{r.get('note') or ''} I still need {', '.join(NEED.get(m, m) for m in status['missing'])}, so I opened "
                                             "**your job profile** for that part. Everything else is filled in.\n\n" + MARK}
        yield {"type": "done"}
        return
    if not chosen:
        yield {"type": "content", "content": f"{r.get('note') or 'Your job profile is ready.'} Search for jobs and I'll apply.\n\n" + MARK}
        yield {"type": "done"}
        return
    if selected is None:
        if result.get("search_id"):
            if not job_hunt.set_pending(result, []):
                yield {"type":"content","content":"The job search changed. Please choose again from the current list."}
                yield {"type":"done"}
                return
        else:
            _pending.clear()
    yield {"type": "status", "content": f"Writing answers for each job from your résumé…"}
    tasks = await apply(chosen, request=request) if request else await apply(chosen)
    yield {"type": "plan_step", "step_id": 2, "status": "completed"}
    lines = [(r["note"] if r["fields"] else "Your job profile was ready.") + " You can change it any time in **your job profile**.",
             "\n" + _task_heading(tasks) + ("" if waiting else " (the top of the list)") + ":"]
    lines += [_line(t) for t in tasks]
    lines.append("\nEach one fills the form and **stops for your OK before submitting**. Questions your profile doesn't answer "
                 "(like work authorization) come to you there.")
    yield {"type": "jobs_applied", "tasks": tasks}
    yield {"type": "content", "content": "\n".join(lines) + "\n\n" + MARK}
    yield {"type": "done"}


class _StaleInspection(Exception):
    pass


class _AlreadyQueued(Exception):
    pass


def _enqueue_application(queue, job, request, title):
    key = job.get("id") or ""
    if not re.fullmatch(r"[a-f0-9]{32}_j\d+", key):
        return queue.create(request, title=title), False
    ref = "xod-job:" + key

    def link(db, new_id):
        # Called inside the task insert transaction. Concurrent retries cannot
        # both commit, even if the first response was lost across a restart.
        if sid := job.get("_checked_session"):
            from app.services import job_inspection
            view = db.execute("SELECT snapshot FROM chat_job_views WHERE session_id=? AND search_id=?",
                              (sid,key.split("_",1)[0])).fetchone()
            if not view or not job_inspection.resolve(json.loads(view[0]), job_inspection.targets_for([job],1)):
                raise _StaleInspection()
        existing = db.execute("SELECT id FROM tasks WHERE external_ref=? AND id<>? LIMIT 1",
                              (ref, new_id)).fetchone()
        if existing:
            raise _AlreadyQueued(existing[0])

    try:
        return queue.create(request, title=title, external_ref=ref, _link=link), False
    except _AlreadyQueued as existing:
        return {"id":existing.args[0]}, True


def _task_heading(tasks):
    reused = sum(bool(t.get("reused")) for t in tasks)
    if reused:
        return f"**{len(tasks)-reused} new, {reused} already in Tasks**"
    return f"**Started {len(tasks)} application{'s' if len(tasks) != 1 else ''}** in Tasks"


async def apply(jobs: List[Dict[str, Any]], *, request="") -> List[Dict[str, Any]]:
    """One task per job (up to 10), each with answers written for that job first (services/job_tailor.py)."""
    from app.services import job_tailor
    from app.services.browser_sandbox import load_user_profile
    from app.services.task_queue import task_queue
    from app.services import job_context
    recall = " Use my earlier chats for missing application details." if job_context._CHAT.search(request) else ""
    unique = {}
    for row in jobs:
        unique.setdefault(row.get("apply_url") or row.get("url") or row.get("id"), row)
    jobs = list(unique.values())[:10]
    draft = _draft_only(request)
    answers = [{} for _ in jobs] if draft else await job_tailor.kits(jobs, load_user_profile())
    out = []
    for j, a in zip(jobs, answers):
        url = j.get("apply_url") or j.get("url")
        if draft:
            try:
                t, reused = _enqueue_application(task_queue, j, f"Fill out this job application {url} and leave it open for review." + recall,
                                      title=f"Draft: {j['title'][:50]} at {j['company']}")
            except _StaleInspection:
                break
            out.append({"task_id": t["id"], "title": j["title"], "company": j["company"], "url": url,
                        "answers": {}, "answers_file": None, "reused": reused})
            continue
        t, reused = _enqueue_application(task_queue, j, f"Apply to the {j['title']} role at {j['company']}: {url} . Fill the application with my profile and upload my "
                              f"résumé, answer questions from my profile, and stop for my OK before submitting." + recall + job_tailor.for_request(j, a),
                              title=f"Apply: {j['title'][:50]} at {j['company']}")
        out.append({"task_id": t["id"], "title": j["title"], "company": j["company"], "url": url,
                    "answers": {} if reused else a, "answers_file": None if reused else job_tailor.save(j, a), "reused": reused})
    return out


async def _present(result: Dict[str, Any], spoken: bool, first: bool = False) -> AsyncGenerator[Dict[str, Any], None]:
    spec = result.get("spec") or {}
    jobs = result.get("jobs") or []
    yield _card(result)
    role = spec.get("role") or "matching"
    exp = f" ({spec['acronym']})" if spec.get("acronym") and first else ""
    if not jobs:
        msg = (f"I couldn't find open {role}{exp} roles on the job boards I checked." if first else
               f"None of the {role} roles match that ({', '.join(result.get('narrowed') or [])}).")
        if result.get("others"):
            msg += "\n\nThese pages might list some:\n" + "\n".join(f"- [{o['title'][:80]}]({o['url']})" for o in result["others"][:5])
        yield {"type": "content", "content": msg + "\n\n" + MARK}
        yield {"type": "done"}
        return
    cos = sorted({j["company"] for j in jobs}, key=lambda c: -sum(1 for j in jobs if j["company"] == c))
    if spoken:
        yield {"type": "content", "content": f"I found {len(jobs)} open {role} roles at {len(cos)} companies, including {', '.join(cos[:3])}. "
                                             "They're on screen; tell me which to apply to.\n\n" + MARK}
        yield {"type": "done"}
        return
    head = (f"**{len(jobs)} open {role}{exp} roles at {len(cos)} companies**, checked live on their own job boards just now"
            + (f" ({', '.join(result['narrowed'])})" if result.get("narrowed") else "") + ".")
    remote = sum(1 for j in jobs if j.get("remote") or "remote" in (j.get("location") or "").lower())
    fresh = sum(1 for j in jobs if (j.get("age_days") or 99) <= 7)
    facts = []
    if fresh:
        facts.append(f"{fresh} posted in the last week")
    if remote:
        facts.append(f"{remote} remote")
    paid = [j for j in jobs if j.get("pay")]
    if paid:
        facts.append(f"{len(paid)} list pay")
    body = [head, ("Hiring most: " + ", ".join(cos[:6]) + ".") if len(cos) > 1 else "", ("; ".join(facts).capitalize() + ".") if facts else "",
            _table(jobs), "",
            "Say **\"apply to 1 and 3\"** (or press **Apply** in the card) and I'll fill in the applications in the background, stopping for your OK "
            "before each submit. Narrow it down with \"only remote\", \"in New York\", or \"no senior roles\"."]
    if first and not profile_status()["ready"]:
        body.append("_Tip: add your details and résumé in **your job profile** (button in the card) so I can apply for you._")
    yield {"type": "content", "content": "\n\n".join(b for b in body if b is not None) + "\n\n" + MARK}
    yield {"type": "done"}
