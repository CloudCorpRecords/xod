"""Per-surface policy registry + expected-account verification (AGE-116).

Modeled on Tree's hard-guards (~/workspace/hard-guards/guards.json): a small
machine-readable registry that says, per surface, which browser kind may
work it, whether a login may ever be attempted there, and which account the
surface is expected to be signed in as. Consulted before a browser
mission's first navigation and again whenever the mission is about to act
on a new host. Fail-closed for listed surfaces: a listed surface that
forbids the current browser kind stops the mission with a precise report.
Unlisted surfaces are unrestricted (the registry is opt-in, like
guards.json).

Registry file: surface_policies.json in Xod's data folder (next to
profile.json). Format:

{
  "surfaces": [
    {
      "surface": "facebook",
      "domains": ["facebook.com"],
      "allowed_browser": "user_chrome",   // or "sandbox" or "any"
      "never_login": true,
      "expected_account": null,           // or an email/name string
      "notes": "Already-signed-in browsers only; never attempt a login."
    }
  ]
}

Expected accounts may also live in profile.json, which is their natural
home (Settings -> Profile):

  "expected_accounts": {"facebook.com": "you@example.com", "example.test": "alex@example.test"}

Resolution order for the expected account of a URL: profile.json
expected_accounts (by registrable domain, then full host), then the
registry entry's expected_account, then an explicit "signed in as X"
phrase in the mission goal itself.
"""

import json
import os
import re
from typing import Any, Dict, List, Optional
from urllib.parse import urlparse

from app.paths import DATA_DIR as XOD_DATA_DIR

POLICY_PATH = str(XOD_DATA_DIR / "surface_policies.json")

# Built-in defaults, used when no registry file exists. These encode the
# standing rules for this household; a registry file replaces them
# wholesale (same contract as guards.json: the file is the registry).
_DEFAULT_POLICIES: List[Dict[str, Any]] = [
    {
        "surface": "facebook",
        "domains": ["facebook.com", "fb.com"],
        "allowed_browser": "user_chrome",
        "never_login": True,
        "expected_account": None,
        "notes": "Never attempt a Facebook login anywhere; already-signed-in browsers only.",
    },
]

_EMAIL_RE = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")


def load_policies() -> List[Dict[str, Any]]:
    try:
        with open(POLICY_PATH, "r", encoding="utf-8") as f:
            data = json.load(f)
        surfaces = data.get("surfaces") if isinstance(data, dict) else data
        if isinstance(surfaces, list):
            return [s for s in surfaces if isinstance(s, dict) and s.get("domains")]
    except FileNotFoundError:
        pass
    except Exception:
        pass
    return list(_DEFAULT_POLICIES)


def _host_of(url: str) -> str:
    if not url:
        return ""
    host = urlparse(url if "://" in url else f"https://{url}").hostname or ""
    return host.lower()


def _domain_matches(host: str, domain: str) -> bool:
    d = (domain or "").lower().strip()
    return bool(d) and (host == d or host.endswith("." + d))


def policy_for_url(url: str, policies: Optional[List[Dict[str, Any]]] = None) -> Optional[Dict[str, Any]]:
    """The registry entry governing this URL's host, or None."""
    host = _host_of(url)
    if not host:
        return None
    for entry in (policies if policies is not None else load_policies()):
        for d in entry.get("domains") or []:
            if _domain_matches(host, d):
                return entry
    return None


def check_browser_allowed(url: str, browser_mode: str,
                          policies: Optional[List[Dict[str, Any]]] = None) -> Optional[str]:
    """None if the current browser kind may work this surface, else the
    precise reason it may not (the mission stops and reports this)."""
    entry = policy_for_url(url, policies)
    if not entry:
        return None
    allowed = (entry.get("allowed_browser") or "any").lower()
    if allowed not in ("any", "") and allowed != (browser_mode or "").lower():
        if entry.get("never_login"):
            return (f"{entry.get('surface') or _host_of(url)} is a never-login surface: it may only be worked "
                    f"in the browser that is already signed in ({allowed}), not in the {browser_mode} browser, "
                    f"which would need a login. I stopped before navigating and typed nothing.")
        return (f"{entry.get('surface') or _host_of(url)} may only be worked in {allowed}, "
                f"not in the {browser_mode} browser. I stopped before navigating and typed nothing.")
    if entry.get("never_login") and (browser_mode or "").lower() != "user_chrome":
        return (f"{entry.get('surface') or _host_of(url)} is a never-login surface: it may only be worked "
                f"where the user is already signed in, not in the {browser_mode} browser. "
                f"I stopped before navigating and typed nothing.")
    return None


def expected_account_for(url: str, profile: Optional[Dict[str, Any]] = None,
                         goal: str = "",
                         policies: Optional[List[Dict[str, Any]]] = None) -> Optional[str]:
    """The account this surface is expected to be signed in as, or None."""
    host = _host_of(url)
    if profile:
        accounts = profile.get("expected_accounts")
        if isinstance(accounts, dict):
            for key in (host, ".".join(host.split(".")[-2:]) if host.count(".") >= 1 else host):
                val = accounts.get(key)
                if isinstance(val, str) and val.strip():
                    return val.strip()
            for key, val in accounts.items():
                if isinstance(val, str) and val.strip() and _domain_matches(host, key):
                    return val.strip()
    entry = policy_for_url(url, policies)
    if entry:
        val = entry.get("expected_account")
        if isinstance(val, str) and val.strip():
            return val.strip()
    if goal:
        for pat in (r"signed in as[:\s]+(" + _EMAIL_RE.pattern + r")",
                    r"should be signed in as[:\s]+(" + _EMAIL_RE.pattern + r")",
                    r"account (?:there|here) should be[:\s]+(" + _EMAIL_RE.pattern + r")",
                    r"my account is[:\s]+(" + _EMAIL_RE.pattern + r")"):
            m = re.search(pat, goal, re.I)
            if m:
                return m.group(1)
    return None


_SIGNED_IN_RES = [
    re.compile(r"signed in as[:\s]+(" + _EMAIL_RE.pattern + r")", re.I),
    re.compile(r"logged in as[:\s]+(" + _EMAIL_RE.pattern + r")", re.I),
    re.compile(r"account[:\s]+(" + _EMAIL_RE.pattern + r")", re.I),
]


def extract_signed_in_identity(page_text: str) -> Optional[str]:
    """The signed-in account a page itself states, or None when the page
    does not say. Only explicit 'signed in as <email>' style markers count;
    a stray email address on a page proves nothing."""
    if not page_text:
        return None
    for rx in _SIGNED_IN_RES:
        m = rx.search(page_text)
        if m:
            return m.group(1)
    return None


def identity_mismatch(page_text: str, expected: Optional[str]) -> Optional[str]:
    """None if the page's stated identity matches the expected account (or
    either is unknown), else a precise mismatch report. A page that states
    a DIFFERENT signed-in account than expected is the wrong-account trap:
    the mission must stop and report, never type credentials to 'fix' it."""
    if not expected:
        return None
    seen = extract_signed_in_identity(page_text or "")
    if not seen:
        return None
    if seen.casefold() == expected.strip().casefold():
        return None
    return (f"This page is signed in as {seen}, not {expected}. I stopped before acting "
            f"and typed nothing. Use the surface that is signed in as {expected}, "
            f"or tell me to work in {seen} instead.")


def looks_like_login_wall(page_text: str) -> bool:
    """A page whose substance is a sign-in form (used with never_login
    policies and expected accounts: a login wall where work was expected to
    be signed in means the surface is logged out)."""
    if not page_text:
        return False
    if extract_signed_in_identity(page_text):
        return False
    low = " ".join(page_text.casefold().split())
    if not re.search(r"\b(?:sign|log)[ -]?in\b",low):
        return False
    # Federated and passwordless walls need not contain a password field.
    return "password" in low or bool(len(low) <= 1200 and re.search(
        r"\b(?:(?:sign|log)[ -]?in (?:is )?(?:required|to continue|to access|to view)|"
        r"please (?:sign|log)[ -]?in again|session (?:has )?expired|"
        r"(?:sign|log)[ -]?in (?:with|as) (?:google|microsoft|apple|sso|[\w.+-]+@))", low))
