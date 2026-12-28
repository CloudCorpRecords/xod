"""Read-only checks of the blank application forms for a saved job search."""
import asyncio
from contextlib import closing
import json
import re
from urllib.parse import urlsplit

from app.services import web_watch

_HOSTS = {
    "jobs.ashbyhq.com": r"/[\w-]+/[a-fA-F0-9-]{36}/application",
    "jobs.lever.co": r"/[\w-]+/[a-fA-F0-9-]{36}/apply",
    "job-boards.greenhouse.io": r"/[\w-]+/jobs/\d+",
    "job-boards.eu.greenhouse.io": r"/[\w-]+/jobs/\d+",
}
_COUNTS = dict(one=1, two=2, three=3, four=4, five=5, ten=10)
_REQUEST = re.compile(
    r"(?:(?:please|can you|could you|would you|go ahead and) )*"
    r"(?:(?:check|inspect|review|look at|open|compare)(?: the)?(?: application)? forms?(?: for| on)?"
    r"|(?:check|see|verify) (?:if|whether)|(?:are|what do|which of))"
    r"(?: the)?(?: (?:first|top) (?P<count>\d+|one|two|three|four|five|ten))?"
    r"(?: (?:these|those|them|applications|jobs|roles|ones|listings|postings))?"
    r"(?: (?:are )?(?:still open|still accepting applications|require|ask for|need)(?: to apply)?)?"
    r"(?: and (?:tell me |show me )?what (?:they|the forms) (?:need|require|ask for))?"
    r"(?:[, ]+(?:without (?:applying|submitting|filling (?:anything|them) (?:in|out))|don['’]t (?:apply|submit)))?[.?!]*",
    re.I)


def targets_for(jobs, count):
    return [{**({"id":j["id"]} if j.get("id") else {}),
             "url":j.get("apply_url") or j.get("url",""), "title":j["title"], "company":j["company"]}
            for j in jobs[:count]]


def route(text, sid):
    """Only attach a follow-up to this conversation's latest job card."""
    from app.services import job_hunt, storage
    from app.agent.jobs import MARK
    if len(text) > 600:
        return
    text = " ".join(text.lower().split())
    question = re.fullmatch(
        r"(?:can you (?:check|tell me) )?what (?:do i need|would i need|is required) to apply"
        r"(?: (?:for|to) (?:these|those|them|(?:the )?(?:first|top) (\d+|one|two|three|four|five|ten)(?: jobs| roles)?))?[.?!]*", text)
    if question:
        text = "check the forms for the top " + (question[1] or "3")
    m = _REQUEST.fullmatch(text)
    if not m or not re.search(r"\b(?:forms?|still open|still accepting applications|to apply)\b", text):
        return
    if job_hunt._session() != sid:
        return
    view = job_hunt.last()
    if not view or not view.get("jobs"):
        return
    prior = next((r for r in reversed(storage.get_session_messages(sid)) if r["role"] == "assistant"), None)
    if not prior or MARK not in prior["content"]:
        return
    raw = m["count"] or "3"
    count = int(_COUNTS.get(raw,raw))
    if not 1 <= count <= 10:
        return {"error":"I can check one to ten application forms at a time. Which group should I check?"}
    return {"forms":targets_for(view["jobs"], count), "search_id":view["search_id"]}


_DRAFT = re.compile(
    r"(?:(?:please|can you|could you|go ahead and|now|just) )*"
    r"(?:draft|prepare|fill out)(?: (?:the |my )?(?:applications?|drafts?) for)? "
    r"(?P<which>(?:only )?(?:the )?(?:verified (?:ones|jobs|roles|forms|applications)|"
    r"ones you (?:verified|checked)|forms you (?:checked|verified))|"
    r"(?:the )?(?:forms?|applications?|jobs?|roles?)? ?#?\d{1,2}(?:(?:, ?| and )#?\d{1,2})*|"
    r"(?:them|those)(?: for (?:me|review))?)"
    r"(?: (?:using|from) (?:my |our )?(?:previous|earlier|other|past|prior) (?:chats|conversations))?"
    r"(?:[, ]+(?:without submitting|don['’]t submit|leave (?:them|it) open for review))?[.!?]*", re.I)


_INVALID = "I couldn’t verify that selection. No drafts started. Verified rows are "
_PARTIAL = "Some checks failed. Say “draft the verified ones” to use just the confirmed forms."
MISSING = "I’m missing profile details for the selected drafts. "


def draft_route(text):
    """Use the actual persisted report, never client-supplied conversation text."""
    from app.services import job_hunt, missions
    if len(text) > 600:
        return
    match = _DRAFT.fullmatch(" ".join(text.split()))
    if not match or not (sid := job_hunt._session()):
        return
    with closing(missions._conn()) as db:
        # Allow a correction after a rejected selection, but never silently
        # skip an intervening search, another topic, or a successful action.
        row = None
        for prior in db.execute("""SELECT id,content,tool_events FROM messages WHERE session_id=? AND role='assistant'
                               ORDER BY created_at DESC,rowid DESC LIMIT 4""", (sid,)):
            if (prior["content"] or "").startswith((_INVALID, _PARTIAL, MISSING)):
                continue
            try:
                events = json.loads(prior["tool_events"] or "[]")
            except ValueError:
                events = []
            ref = next((ev.get("id") for ev in events if isinstance(ev,dict)
                        and ev.get("type") == "work_reference"), None) if isinstance(events,list) else None
            row = db.execute("""SELECT w.form_targets,w.samples,m.state,c.finished
                FROM chat_work c JOIN web_watches w ON w.mission=c.mission
                JOIN missions m ON m.id=c.mission
                WHERE c.session=? AND w.form_targets IS NOT NULL AND (c.reply=? OR c.mission=?)""",
                (sid,prior["id"],ref)).fetchone()
            break
    which = match["which"].lower()
    if not row:
        if "verified" in which or "you checked" in which:
            return {"mode":"checked", "error":"Check the application forms in this chat first so I know which jobs you mean."}
        return
    if not row["finished"] or row["state"] != "done":
        return {"mode":"checked", "error":"The form check hasn’t completed successfully. I haven’t started any drafts."}
    targets, samples = json.loads(row["form_targets"]), json.loads(row["samples"])
    verified = [i for i,(target,sample) in enumerate(zip(targets,samples),1)
                if target.get("id") and target["url"] == sample.get("url") and supported(target["url"])
                and sample.get("form")]
    numbers = [int(n) for n in re.findall(r"\d+", which)]
    if not verified:
        return {"mode":"checked", "error":"Please run a new form check before preparing drafts."}
    if numbers and (len(set(numbers)) != len(numbers) or not set(numbers) <= set(verified)):
        return {"mode":"checked", "error":_INVALID + ", ".join(map(str,verified)) + "."}
    if not numbers and len(verified) != len(targets) and "verified" not in which:
        return {"mode":"checked", "error":_PARTIAL}
    return {"mode":"checked","targets":[targets[n-1] for n in (numbers or verified)]}


def resolve(view, targets):
    """A new search, changed address or removed card invalidates the selection."""
    rows = {j["id"]:j for j in (view or {}).get("jobs", []) if j.get("id")}
    chosen = [rows[t["id"]] for t in targets if t.get("id") in rows]
    if not chosen or targets_for(chosen,len(chosen)) != targets:
        return []
    return chosen


def supported(url):
    if not web_watch.valid_url(url):
        return False
    u = urlsplit(url)
    return bool(u.netloc in _HOSTS and re.fullmatch(_HOSTS[u.netloc], u.path, re.ASCII))


_EMAIL = 'input[type="email"],input[name="email"],input#email,input[autocomplete="email"]'
# Capture labels and presence only. Never read field values, select, type or click.
_READ = r"""(() => {
  const inputs = [...document.querySelectorAll('input,textarea,select')];
  const visible = e => e.getClientRects().length && getComputedStyle(e).visibility !== 'hidden';
  const question = e => {
    const labelled = (e.getAttribute('aria-labelledby') || '').split(/\s+/)
      .map(id => document.getElementById(id)?.innerText).filter(Boolean).join(' ');
    const group = e.closest('.application-question') || e.closest('.application-field, .form-group, fieldset');
    const heading = group?.querySelector('.application-label, .application-question-title, legend, .field-label');
    const label = labelled || e.getAttribute('aria-label') || heading?.innerText || e.labels?.[0]?.innerText;
    const fallback = /^[a-zA-Z][a-zA-Z _-]{1,40}$/.test(e.name) ? e.name.replace(/[_-]/g,' ') : '';
    const text = (label || fallback).replace(/\s+/g,' ').replace(/[\s*✱]+$/u,'').trim();
    if (!text || /^(?:cards?\[|field\d+$)|[a-f0-9]{8}-[a-f0-9]{4}-/i.test(text)) return '';
    return text.length > 160 ? text.slice(0,157) + '…' : text;
  };
  const questions = inputs.filter(e => visible(e) && e.type !== 'hidden' &&
      (e.required || e.getAttribute('aria-required') === 'true' || e.closest('.required-field') ||
       Array.from(e.labels || []).some(l => l.innerText.includes('*'))))
    .map(question).filter(Boolean);
  return {url: location.href, heading: document.title + ' ' + document.body.innerText.slice(0,1500),
          email: [...document.querySelectorAll('EMAIL_CONTROL')].some(visible),
          upload: inputs.some(e => e.type === 'file'), count: inputs.filter(visible).length,
          required: [...new Set(questions)].slice(0,8)};
})()""".replace("EMAIL_CONTROL", _EMAIL)


async def inspect(sb, target):
    url = target["url"]
    page = await sb.navigate(url, inspect_only=True)
    status = page.get("http_status")
    if isinstance(status,int) and status >= 400:
        raise ValueError(f"Page unavailable (HTTP {status})")
    if not page.get("success"):
        raise ValueError("could not load the application")
    for _ in range(20):
        data = (await sb.evaluate_js(_READ)).get("result") or {}
        if data.get("url","").rstrip("/") != url.rstrip("/"):
            raise ValueError("the posting redirected to another page")
        if data.get("email") and data.get("count",0) >= 3:
            break
        await asyncio.sleep(.4)
    else:
        raise ValueError("could not verify a visible form")
    title = " ".join(target["title"].casefold().split())
    heading = " ".join(data["heading"].casefold().split())
    if not title or title not in heading:
        raise ValueError("the job title changed")
    return {k:data[k] for k in ("count","upload","required")}


def report(spec, rows):
    def plain(value):
        return web_watch._plain(" ".join(value.split()))
    targets = spec["forms"]
    verified = sum("form" in row for row in rows)
    lines = [f"Checked {len(rows)} of {len(targets)} listings. Found {verified} matching application forms. "
             "I didn’t fill or submit anything."]
    for n,(target,row) in enumerate(zip(targets,rows),1):
        label = plain(f"{target['company']} — {target['title']}")
        if supported(target["url"]):
            label = f"[{label}]({target['url']})"
        if "form" not in row:
            detail = "Unverified. " + plain(row["error"])
        else:
            form = row["form"]
            detail = f"{form['count']} visible controls, email field present"
            detail += ", file upload available." if form["upload"] else "."
            if form["required"]:
                detail += " Fields marked required include " + ", ".join(plain(x) for x in form["required"]) + "."
        lines.append(f"{n}. {label}  \n{detail}")
    lines.append("A visible form doesn’t guarantee the employer is still hiring.")
    if verified and len(rows) == len(targets) and all(t.get("id") for t in targets):
        lines.append("To fill the confirmed forms for review, say “draft the verified ones” or specify row numbers.")
    return "\n\n".join(lines)
