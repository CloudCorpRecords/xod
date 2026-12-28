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


_PAY = r"(?:usd\s*\$?|\$)\s*((?:\d{1,3}(?:,\d{3})+|\d{1,7})(?:\.\d{1,2})?)\s*(k?)\b"
_MIN_PAY = re.compile(r"(?:\b(?:at least|no less than|minimum(?: of)?|salary floor(?: of)?|pay floor(?: of)?)\s+"
                      + _PAY + r"|" + _PAY + r"\s*(?:\+|or (?:more|higher)\b))",re.I)
_NON_ANNUAL = re.compile(r"\b(?:hour|month|week|day)(?:s|ly)?\b|\bdaily\b|/(?:hr|mo|wk)|\b(?:cad|aud|nzd|sgd|hkd|eur|gbp|inr)\b|[a-z]\$|[€£]",re.I)
_YEAR_LIMIT = re.compile(r"\b(?:at most|no more than|up to|maximum of|max|exclude (?:roles |jobs )?requiring (?:over|more than))\s+(\d{1,2})\s*(?:years?|yrs?)\b",re.I)


def _amount(number, scale):
    value = float(number.replace(",", "")) * (1000 if scale else 1)
    return value if 10000 <= value <= 100000000 else None


def pay_floor(query):
    matches = list(_MIN_PAY.finditer(query))
    if len(matches)!=1 or _NON_ANNUAL.search(query):
        return None
    match = matches[0]
    if re.match(r"[,.]\d",query[match.end():]):
        return None
    return _amount(match[1] or match[3], match[2] or match[4])


def _annual_floor(job):
    text = str(job.get("pay") or "").lower()
    if job.get("pay_interval") and str(job["pay_interval"]).casefold() not in {"year", "yearly", "annual", "annually", "per-year"}:
        return None
    if _NON_ANNUAL.search(text) or re.search(r"\b(?:up to|maximum|bonus only|equity only)\b",text):
        return None
    # Do not treat a bonus or an on-target estimate as a guaranteed lower bound.
    if re.search(r"\b(?:bonus|commission|ote|on[- ]target earnings|equity)\b",text):
        return None
    amounts = []
    for match in re.finditer(_PAY,text):
        amount = _amount(match[1],match[2])
        if not amount or re.match(r"[,.]\d",text[match.end():]):
            return None
        amounts.append(amount)
    return min(amounts,default=None)


def meets_condition(jobs, condition):
    """A named group must satisfy the entire condition. Never substitute other rows."""
    condition = condition.casefold().strip()
    if re.fullmatch(r"(?:they(?: are|'re)|it(?: is|'s)) (?:fully )?remote",condition):
        return all(remote(job) for job in jobs)
    years = re.fullmatch(r"(?:they require|it requires) (.+?)(?: of experience)?",condition)
    if years and _YEAR_LIMIT.fullmatch(years[1]) and not years[1].startswith("exclude"):
        return len(apply(jobs,years[1])[0])==len(jobs)
    pay = re.fullmatch(r"(?:they pay|it pays) (.+?)(?: (?:a year|annually|per year))?",condition)
    if pay and _MIN_PAY.fullmatch(pay[1]) and pay_floor(pay[1]) is not None:
        return len(apply(jobs,pay[1])[0])==len(jobs)
    return False


def limits(query, previous=None):
    """Replace only explicitly changed numeric preferences on a saved shortlist."""
    rules = dict(previous or {})
    if cap := _YEAR_LIMIT.search(query):
        rules["years"] = int(cap[1])
    if (floor := pay_floor(query)) is not None:
        rules["minimum"] = floor
    if re.search(r"\b(?:highest[- ]paying|highest salary|highest pay first|best[- ]paid)\b",query,re.I):
        rules["by_pay"] = True
    elif re.search(r"\b(?:newest|latest|recent|new ones)\b",query,re.I):
        rules.pop("by_pay",None)
    return rules


def apply(jobs, query, *, rules=None):
    low = query.casefold()
    strict = bool(re.search(r"\b(?:only remote|remote[- ]only|fully remote|strictly remote|must be remote)\b", low))
    if rules is None:
        rules = limits(low)
    # "Find remote jobs" is a requirement on its own. Keep mixed and
    # explicitly optional arrangements as ranking preferences.
    wants_remote = re.search(r"\bremote\b", low) and not re.search(
        r"\b(?:hybrid|on[ -]?site|in[ -]?office|not remote|non[ -]?remote|prefer(?:ably|red)? remote|"
        r"remote (?:is )?(?:preferred|optional|a plus)|open to remote)\b", low)
    notes = []
    if strict or wants_remote:
        jobs = [job for job in jobs if remote(job)]
        notes.append("remote")
    if "years" in rules:
        limit = rules["years"]
        jobs = [job for job in jobs if (years := _required(job)) is not None and years <= limit]
        notes.append(f"stated requirement up to {limit} years")
    minimum = rules.get("minimum")
    if minimum is not None:
        jobs = [job for job in jobs if (amount := _annual_floor(job)) is not None and amount >= minimum]
        notes.append(f"listed annual USD minimum of at least ${minimum:,.0f}")
    if rules.get("by_pay"):
        def by_pay(item):
            job, pay = item
            years = _required(job)
            return -pay, years if years is not None else 999, str(job.get("id") or job.get("url") or "")
        priced = [(job, floor) for job in jobs if (floor := _annual_floor(job)) is not None]
        jobs = [job for job, _ in sorted(priced, key=by_pay)]
        notes.append("highest listed annual USD minimum first")
    return jobs, notes
