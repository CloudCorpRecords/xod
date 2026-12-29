"""Read-only, time-bounded web checks. No account, persistent browser or model required."""
import asyncio
from contextlib import closing, asynccontextmanager
import html
import ipaddress
import json
import re
import socket
import tempfile
import time
from urllib.parse import urlsplit
import uuid

from app.services import missions as M

_FEEDS = {
    "hacker news": ("https://news.ycombinator.com/", ".titleline > a:first-child"),
    "lobsters": ("https://lobste.rs/", "a.u-url"),
    "github trending": ("https://github.com/trending", "article.Box-row h2 a"),
}
_GENERIC = "main h2, main h3, article h2, article h3, [role=main] h2, [role=main] h3"
_URL = re.compile(r"https://[^\s,<>]+", re.I)
_DURATION = r"(\d+|a|an|one|two|three|five|ten|fifteen|thirty)\s*(minutes?|mins?|hours?|hrs?)\b"
_NUM = dict(a=1, an=1, one=1, two=2, three=3, five=5, ten=10, fifteen=15, thirty=30)


def _seconds(match):
    count, unit = match.groups()
    return int(_NUM.get(count, count)) * (3600 if unit.startswith("h") else 60)


def parse(goal):
    """Require an explicit duration, a monitoring verb and identifiable public sources."""
    text = " ".join(goal.lower().split())
    text = re.sub(r"\bevery (hour|minute)\b", r"every one \1", text)
    text = re.sub(r"\b(?:for|over|during) (?:the )?next (hour|minute)\b", r"for one \1", text)
    if not re.match(r"^(?:(?:can|could|will|would) you |please |i (?:want|need) you to |"
                    r"(?:for|over|during) (?:the )?(?:next )?(?:\d+|one|two|three|an?) (?:minutes?|hours?)[, ]+|"
                    r"go ahead and )*(?:watch|monitor|track|check|keep an eye on)\b", text):
        return
    durations = list(re.finditer(r"\b(?:for|over|during)\s+(?:the\s+)?(?:next\s+)?" + _DURATION, text))
    intervals = list(re.finditer(r"\bevery\s+" + _DURATION, text))
    if len(durations) != 1 or len(intervals) > 1 or ("every " in text and not intervals):
        return
    duration = _seconds(durations[0])
    interval = _seconds(intervals[0]) if intervals else min(300, duration)
    if not 60 <= interval <= duration <= 86400 or duration % interval or duration // interval > 120:
        return
    rest = _URL.sub(" ", text)
    if re.search(r"\b(?:log ?in|sign ?in|click|fill|write|save|download|buy|order|contact|notify|"
                 r"price|inventory|stock|availability|send|reply|post|pay|email|delete|submit|"
                 r"search|apply|alert|if|unless|only|don't|without|do not|ignore|instead|except|skip)\b", rest):
        return
    urls = [m[0].rstrip(".,!?") for m in _URL.finditer(goal)]
    for name, (url, _) in _FEEDS.items():
        if re.search(r"\b" + re.escape(name) + r"\b", rest):
            urls.append(url)
    urls = list(dict.fromkeys(urls))
    if not 1 <= len(urls) <= 4 or re.search(r"\bhttp:|\b[\w-]+\.[a-z]{2,}\b", rest):
        return
    if any(not valid_url(url) for url in urls) or interval < 30 * len(urls):
        return
    if any(url not in {v[0] for v in _FEEDS.values()} for url in urls):
        if not re.search(r"\b(?:headlines?|headings?|titles?)\b", rest):
            return
    return {"urls":urls, "interval":interval, "rounds":duration // interval + 1}


def valid_url(url):
    try:
        u = urlsplit(url)
        host = u.hostname or ""
        return (u.scheme == "https" and len(url) <= 512 and u.netloc == host
                and re.fullmatch(r"(?:[a-z0-9-]+\.)+[a-z]{2,}", host) is not None
                and not host.endswith((".localhost", ".internal", ".local", ".lan", ".home"))
                and not u.query and not u.fragment and "\\" not in url
                and not re.search(r"/(?:logout|delete|unsubscribe|confirm|signout|reset)(?:/|$)", u.path, re.I))
    except ValueError:
        return False


@asynccontextmanager
async def _watch_profile():
    # Chrome can leave hundreds of small files. Windows cleanup may wait on
    # file locks, so keep it away from chat streams and mission polling.
    tmp = tempfile.TemporaryDirectory(prefix="xod-watch-", ignore_cleanup_errors=True)
    try:
        yield tmp.name
    finally:
        await asyncio.to_thread(tmp.cleanup)


async def observe(url, *, form=None, research=False):
    """One ephemeral profile per page. Never read from, or navigate, a personal tab."""
    from app.services.browser_sandbox import BrowserSandboxService
    from app.services.browser_run import run_browser_steps
    if not valid_url(url):
        raise ValueError("invalid public URL")
    addresses = await asyncio.get_running_loop().getaddrinfo(urlsplit(url).hostname, 443, type=socket.SOCK_STREAM)
    if not addresses or not all(ipaddress.ip_address(a[4][0]).is_global for a in addresses):
        raise ValueError("not a public destination")
    selector = next((v[1] for v in _FEEDS.values() if v[0] == url), _GENERIC)
    async with _watch_profile() as profile:
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            port = sock.getsockname()[1]
        sb = BrowserSandboxService(port=port, data_dir=profile, session_id="watch-" + uuid.uuid4().hex, fresh_profile=True)
        sb.headless = True
        try:
            if research:
                from app.services.web_research import inspect
                return await inspect(sb,url)
            if form:
                from app.services.job_inspection import inspect
                return await inspect(sb, form)
            rec = await run_browser_steps(sb, [
                {"action":"navigate","url":url},
                {"action":"wait","target":selector,"timeout_sec":8},
                {"action":"extract","name":"page"}], owner=sb.session_id, max_recoveries=1)
            if rec["status"] != "completed" or (rec.get("final_url") or "").rstrip("/") != url.rstrip("/"):
                raise ValueError("destination or page contents could not be verified")
            # The script is fixed. Neither the request nor page text is evaluated.
            expr = """(() => ({url:location.href, titles:Array.from(document.querySelectorAll(%s))
                .filter(e=>e.getClientRects().length).map(e=>e.innerText.trim()).filter(Boolean)
                .slice(0,30)}))()""" % json.dumps(selector)
            read = (await sb.evaluate_js(expr)).get("result") or {}
            if read.get("url") != rec["final_url"]:
                raise ValueError("page changed during capture")
            body = " ".join(rec["extracts"]["page"].split())
            titles = list(dict.fromkeys(" ".join(t.split()) for t in read.get("titles", [])))
            titles = [t for t in titles if 2 <= len(t) <= 240 and t in body][:10]
            if not titles or re.search(r"captcha|verify you are human|just a moment|access denied", body[:300], re.I):
                raise ValueError("missing headings or access challenge")
            return titles
        finally:
            await asyncio.to_thread(sb.close)


def plan(spec):
    return {"web_watch":spec, "subtasks":[{"title":"Check public headlines",
            "instruction":"Compare visible headlines at the requested intervals.", "expected_effects":[]}]}


def _plain(text):
    return re.sub(r"([\\\[\]*_#~\x60])", r"\\\1", html.escape(text,quote=False))


def summary(spec, rows):
    total = spec["rounds"] * len(spec["urls"])
    valid = sum(bool(r.get("titles")) for r in rows)
    lines = [f"Verified {valid} of {total} page checks. Comparing up to 10 visible headings per page."]
    if rows:
        lines.append("Last check at " + time.strftime("%H:%M:%S", time.localtime(rows[-1]["at"])) + " local time.")
    for url in spec["urls"]:
        group = [r for r in rows if r["url"] == url]
        good = [r for r in group if r.get("titles")]
        lines.append("\n" + _plain(url))
        if len(group) > len(good):
            lines.append(f"{len(group) - len(good)} checks missed or unverified.")
        if not good:
            lines.append("No verified readings yet.")
            continue
        first, last = good[0]["titles"], good[-1]["titles"]
        lines.append("Latest top heading — " + _plain(last[0]))
        if len(good) < 2:
            continue
        seen = set(first)
        additions = []
        for r in good[1:]:
            additions.extend(t for t in r["titles"] if t not in seen)
            seen.update(r["titles"])
        changes = sum(a["titles"] != b["titles"] for a,b in zip(good, good[1:]))
        if not changes:
            lines.append("No changes between verified readings.")
        else:
            lines.append(f"List changes: {changes}. New headings: {len(additions)}.")
            if last[0] != first[0]:
                lines.append("Original top heading — " + _plain(first[0]))
        lines.extend("- " + _plain(t) for t in additions[-5:])
    return "\n\n".join(lines)


def _claim_token():
    # Local SQLite workspace. Retain a unique nonce to fence late writes,
    # including a second attempt by the same process.
    import psutil
    nonce = uuid.uuid4().hex
    try:
        owner = psutil.Process()
        return f"read:{owner.pid}:{owner.create_time()}:{nonce}"
    except (psutil.Error,OSError):
        return nonce


def recover_abandoned(db):
    """Only reclaim dead owners. Legacy or unverifiable readers keep their lease."""
    claims = db.execute("""SELECT w.mission,w.token FROM web_watches w
        JOIN missions m ON m.id=w.mission
        WHERE m.state='running' AND w.token LIKE 'read:%' AND w.due>?""",
        (time.time(),)).fetchall()
    if not claims:
        return
    import psutil
    for mid, token in claims:
        try:
            if not re.fullmatch(r"read:[1-9]\d*:\d+\.\d+:[0-9a-f]{32}", token):
                continue
            _,pid,birth,_ = token.split(":")
            owner = psutil.Process(int(pid))
            if abs(owner.create_time()-float(birth))<.01:
                continue
        except psutil.NoSuchProcess:
            pass
        except (psutil.Error,OSError,ValueError,OverflowError):
            continue
        with db:
            db.execute("""UPDATE web_watches SET due=0,token=NULL
                          WHERE mission=? AND token=?""",(mid,token))


async def _transaction(fn, *args):
    # Do not release a lease while the thread that acquired it can still
    # commit. Drain the transaction on cancellation before token cleanup.
    task = asyncio.create_task(asyncio.to_thread(fn, *args))
    try:
        return await asyncio.shield(task)
    except asyncio.CancelledError:
        await asyncio.gather(task, return_exceptions=True)
        raise


def _claim_page(mid,spec,token,now):
    with closing(M._conn()) as db, db:
        stamp = now()
        if not db.execute("""UPDATE web_watches SET token=?, due=? WHERE mission=? AND due<=?
                AND NOT EXISTS (SELECT 1 FROM chat_work_holds h WHERE h.mission=web_watches.mission)
                AND EXISTS (SELECT 1 FROM missions WHERE id=? AND state='running')""",
                (token, stamp + (240 if spec.get("research") else 100), mid, stamp, mid)).rowcount:
            return None
        rows = json.loads(db.execute("SELECT samples FROM web_watches WHERE mission=?", (mid,)).fetchone()[0])
    return stamp,rows


def _release_page(mid,token):
    with closing(M._conn()) as db, db:
        db.execute("UPDATE web_watches SET token=NULL,due=0 WHERE mission=? AND token=?",
                   (mid,token))


async def tick(mission, now=time.time):
    """Claim one due page. Advance the cursor and evidence in the same transaction."""
    mid = mission["id"]
    spec = mission["plan"]["web_watch"]
    token = _claim_token()
    try:
        claim = await _transaction(_claim_page,mid,spec,token,now)
        if claim is None:
            return False
        stamp,rows = claim
        return await _read_claim(mission,now,token,stamp,rows)
    except (asyncio.CancelledError,Exception):
        # A graceful shutdown can leave the process alive. Do not make a
        # replacement driver wait for its own old lease to expire.
        await _transaction(_release_page,mid,token)
        raise


async def _read_claim(mission,now,token,stamp,rows):
    mid = mission["id"]
    start = mission["started_at"]
    spec = mission["plan"]["web_watch"]
    if spec.get("research"):
        from app.services import web_research
        last, report, verified = await web_research.step(mission,rows,now)
        next_due = 0
        usable = verified >= 2
    else:
        forms = spec.get("forms")
        total = len(spec["urls"]) * spec["rounds"]
        # Skip an outage in one scan, without replaying historical requests.
        while len(rows) < total:
            n, index = divmod(len(rows), len(spec["urls"]))
            url = spec["urls"][index]
            due = start + n * spec["interval"]
            if not forms and stamp - due >= spec["interval"]:
                rows.append({"url":url, "at":due, "round":n, "error":"missed interval"})
                continue
            row = {"url":url, "at":stamp, "round":n}
            try:
                if forms:
                    from app.services import job_inspection
                    if not job_inspection.supported(url):
                        raise ValueError("Unsupported application address")
                    row["form"] = await asyncio.wait_for(observe(url, form=forms[index]), timeout=45)
                else:
                    row["titles"] = await asyncio.wait_for(observe(url), timeout=45)
            except Exception as exc:
                if forms and isinstance(exc, TimeoutError):
                    row["error"] = "The page took too long to respond."
                elif forms and type(exc) is not ValueError:
                    row["error"] = "The application page could not be read."
                else:
                    row["error"] = str(exc)[:100] if type(exc) is ValueError else type(exc).__name__
            rows.append(row)
            break
        last = len(rows) == total
        next_due = 0 if last else start + len(rows) // len(spec["urls"]) * spec["interval"]
        if forms:
            from app.services import job_inspection
            report = job_inspection.report(spec, rows)
            verified = sum("form" in r for r in rows)
            usable = verified > 0
        else:
            report = summary(spec, rows)
            verified = sum(bool(r.get("titles")) for r in rows)
            usable = all(sum(bool(r.get("titles")) for r in rows if r["url"] == u) >= 2 for u in spec["urls"])
    return await _transaction(_save_page,mid,spec,token,stamp,rows,now,last,report,verified,next_due,usable)


def _save_page(mid,spec,token,stamp,rows,now,last,report,verified,next_due,usable):
    encoded = json.dumps(rows)
    with closing(M._conn()) as db, db:
        finished = now()
        if not db.execute("""UPDATE web_watches SET samples=?, due=?, token=NULL
                WHERE mission=? AND token=? AND EXISTS (SELECT 1 FROM missions WHERE id=? AND state='running')""",
                (encoded, next_due, mid, token, mid)).rowcount:
            return False
        status = ("done" if usable else "failed") if last else "working"
        verdict = ("verified" if verified == len(rows) else "unverifiable") if usable else "failed"
        evidence = f"{verified} of {len(rows)} page reads verified."
        if spec.get("research") and report.startswith("Partial coverage. "):
            verdict = "unverifiable" if usable else "failed"
            evidence += " Some requested outcomes lack direct support."
        if spec.get("comparison"):
            from app.services import research_comparison
            gaps = research_comparison.missing(spec["comparison"],rows)
            verdict = ("unverifiable" if gaps else "verified") if usable else "failed"
            evidence = f"{verified} of 2 options have evidence. {len(gaps)} matches missing."
        db.execute("""UPDATE mission_subtasks SET status=?, claimed=?, evidence=?, verified_status=?,
                   started_at=COALESCE(started_at,?), finished_at=? WHERE mission_id=?""",
                   (status, report, json.dumps([evidence]),
                    verdict if last else None, stamp, finished if last else None, mid))
        db.execute("UPDATE missions SET updated_at=? WHERE id=?", (finished, mid))
    return last



def history(db, sid):
    """Summarize captured changes for the most recent watch in this thread."""
    item = db.execute("""SELECT w.samples FROM web_watches w JOIN chat_work c ON c.mission=w.mission
        JOIN messages m ON m.id=c.reply AND m.session_id=c.session
        JOIN missions x ON x.id=w.mission
        WHERE c.session=? AND w.form_targets IS NULL AND json_extract(x.plan_json,'$.web_watch.research') IS NULL ORDER BY m.rowid DESC LIMIT 1""", (sid,)).fetchone()
    if not item:
        return
    rows = json.loads(item[0])
    if not rows:
        return "The first check is still pending."
    lines, last = [], {}
    for row in rows:
        url = row["url"]
        label = time.strftime("%H:%M:%S", time.localtime(row["at"])) + " · " + _plain(urlsplit(url).hostname)
        titles = row.get("titles")
        if row.get("error") == "missed interval":
            detail = "Missed interval"
        elif not titles:
            detail = "No verified reading"
        elif url not in last:
            detail = "First reading — " + _plain(titles[0])
        else:
            old = last[url]
            additions = [t for t in titles if t not in old]
            if additions:
                detail = f"{len(additions)} new — " + _plain(additions[0])
            elif old != titles:
                detail = "Order or membership changed"
            else:
                detail = "Unchanged"
        if titles:
            last[url] = titles
        lines.append(f"- {label} · {detail}")
    return f"Latest {min(30, len(rows))} of {len(rows)} page checks (local time)\n\n" + "\n".join(lines[-30:])
