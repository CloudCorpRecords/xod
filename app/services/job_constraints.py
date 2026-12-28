"""Apply explicit job search constraints to board evidence before showing a shortlist."""
import re


def remote(job):
    mode = str(job.get("workplace") or "").casefold()
    location = str(job.get("location") or "").casefold()
    if re.search(r"\b(?:hybrid|on[ -]?site|non[ -]?remote|not remote|in[ -]?office)\b", mode+" "+location):
        return False
    return mode == "remote" or bool(job.get("remote") or re.search(r"\bremote\b", location))


def _required(job):
    # Ignore company age, benefits and unrelated numbers. Missing evidence stays unknown.
    text = " ".join(str(job.get(k) or "") for k in ("title", "summary")).lower()
    return required_years(text, job.get("required_years"))


def required_years(text, base=None):
    values = [base] if type(base) is int else []
    for clause in re.split(r"[.;\n]", text.casefold()):
        if re.search(r"\b(?:preferred|optional|nice to have|bonus)\b", clause):
            continue
        for match in re.finditer(r"\b(\d{1,2})(?:\+|\s*[-–]\s*\d{1,2})?\s*(?:years?|yrs?)\b", clause):
            before, after = clause[:match.start()], clause[match.end():]
            if (re.search(r"(?:require[sd]?|minimum(?: of)?|at least|experience[: ]+)\s*$", before)
                    or re.match(r"\s*(?:of )?(?:(?:professional|relevant|work|industry|prior|hands-on|technical|software|engineering|development|commercial|full[- ]time|programming|related) ){0,4}experience\b", after)):
                values.append(int(match[1]))
    return max(values, default=None)


def _annual_floor(job):
    text = str(job.get("pay") or "").lower()
    if job.get("pay_interval") and str(job["pay_interval"]).casefold() not in {"year", "yearly", "annual", "annually", "per-year"}:
        return None
    if re.search(r"hour|month|week|day|/(?:hr|mo|wk)|\b(?:cad|aud|nzd|sgd|hkd)\b|[a-z]\$|[€£]", text):
        return None
    match = re.search(r"(?:usd\s*\$?|\$)\s*(\d[\d,]*(?:\.\d+)?)\s*(k?)\b", text)
    if not match:
        return None
    number = float(match[1].replace(",", "")) * (1000 if match[2] else 1)
    return number if number >= 10000 else None


def apply(jobs, query):
    low = query.casefold()
    strict = bool(re.search(r"\b(?:only remote|remote[- ]only|fully remote|strictly remote|must be remote)\b", low))
    cap = re.search(r"\b(?:at most|no more than|up to|maximum of|max|exclude (?:roles |jobs )?requiring (?:over|more than))\s+(\d{1,2})\s*(?:years?|yrs?)\b", low)
    order = bool(re.search(r"\b(?:highest[- ]paying|highest salary|highest pay first|best[- ]paid)\b", low))
    # "Find remote jobs" is a requirement on its own. Keep mixed and
    # explicitly optional arrangements as ranking preferences.
    wants_remote = re.search(r"\bremote\b", low) and not re.search(
        r"\b(?:hybrid|on[ -]?site|in[ -]?office|not remote|non[ -]?remote|prefer(?:ably|red)? remote|"
        r"remote (?:is )?(?:preferred|optional|a plus)|open to remote)\b", low)
    notes = []
    if strict or wants_remote:
        jobs = [job for job in jobs if remote(job)]
        notes.append("remote")
    if cap:
        limit = int(cap[1])
        jobs = [job for job in jobs if (years := _required(job)) is not None and years <= limit]
        notes.append(f"stated requirement up to {limit} years")
    if order:
        def by_pay(item):
            job, pay = item
            years = _required(job)
            return -pay, years if years is not None else 999, str(job.get("id") or job.get("url") or "")
        priced = [(job, floor) for job in jobs if (floor := _annual_floor(job)) is not None]
        jobs = [job for job, _ in sorted(priced, key=by_pay)]
        notes.append("highest listed annual USD minimum first")
    return jobs, notes
