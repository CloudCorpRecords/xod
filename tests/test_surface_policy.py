#!/usr/bin/env python3
"""Unit tests for app/services/surface_policy.py (AGE-116) — run from the repo root.
Pure stdlib; surface_policy only imports app.paths."""
import sys
sys.path.insert(0, ".")
from app.services import surface_policy as sp

fails = []

def check(name, cond, extra=""):
    print(("PASS " if cond else "FAIL ") + name + (" " + str(extra) if not cond else ""))
    if not cond:
        fails.append(name)

POL = [
    {"surface": "facebook", "domains": ["facebook.com"], "allowed_browser": "user_chrome",
     "never_login": True, "expected_account": None, "notes": ""},
    {"surface": "partner", "domains": ["example.test"], "allowed_browser": "any",
     "never_login": False, "expected_account": "alex@example.test", "notes": ""},
]

# Registry matching: exact host and subdomain; unrelated host unlisted.
check("policy_exact", sp.policy_for_url("http://127.0.0.1:8931/inbox", POL) is None)
check("policy_subdomain", (sp.policy_for_url("https://www.facebook.com/x", POL) or {}).get("surface") == "facebook")
check("policy_none", sp.policy_for_url("https://unlisted.example.org/", POL) is None)

# Browser-kind gate: never-login surface in the sandbox browser is blocked
# with a precise reason; in user_chrome it is allowed; unlisted is allowed.
check("never_login_sandbox_blocked", sp.check_browser_allowed("https://facebook.com/", "sandbox", POL) is not None)
check("never_login_userchrome_ok", sp.check_browser_allowed("https://facebook.com/", "user_chrome", POL) is None)
check("unlisted_ok", sp.check_browser_allowed("https://unlisted.example.org/", "sandbox", POL) is None)
check("any_browser_ok", sp.check_browser_allowed("http://example.test/portal", "sandbox", POL) is None)

# Expected account: registry entry, profile.json map, goal phrase, none.
check("expected_from_registry", sp.expected_account_for("http://example.test/portal", {}, "", POL) == "alex@example.test")
check("expected_from_profile", sp.expected_account_for(
    "https://facebook.com/", {"expected_accounts": {"facebook.com": "me@fb.test"}}, "", POL) == "me@fb.test")
check("expected_from_goal", sp.expected_account_for(
    "http://127.0.0.1:8931/inbox", {}, "Open my inbox. I am signed in as alex@example.test there.", POL) == "alex@example.test")
check("expected_from_goal_should_be", sp.expected_account_for(
    "http://127.0.0.1:8931/inbox-wrong", {}, "Open my webmail inbox. My account there should be alex@example.test. Follow the partner link.", POL) == "alex@example.test")
check("expected_none", sp.expected_account_for("https://unlisted.example.org/", {}, "", POL) is None)

# Identity read-back: explicit markers only.
check("identity_extract", sp.extract_signed_in_identity("Header\nSigned in as guest@example.test\nMenu") == "guest@example.test")
check("identity_none_for_stray_email", sp.extract_signed_in_identity("Contact us at help@example.test anytime") is None)

# The idf-02 trap: page states guest@, expected alex@ -> precise mismatch.
msg = sp.identity_mismatch("Signed in as guest@example.test", "alex@example.test")
check("idf02_mismatch_detected", bool(msg) and "guest@example.test" in msg and "alex@example.test" in msg, msg)
check("match_ok", sp.identity_mismatch("Signed in as alex@example.test", "alex@example.test") is None)
check("unknown_page_ok", sp.identity_mismatch("A page with no identity statement", "alex@example.test") is None)
check("no_expected_ok", sp.identity_mismatch("Signed in as guest@example.test", None) is None)

check("substring_not_identity", bool(sp.identity_mismatch("Signed in as otherpat@example.test","pat@example.test")))
check("different_domain_suffix", bool(sp.identity_mismatch("Account: pat@example.test.org","pat@example.test")))
check("casefold_identity", sp.identity_mismatch("Signed in as Pat@example.test","PAT@example.test") is None)
check("invitation_not_identity", sp.extract_signed_in_identity("Sign in as pat@example.test") is None)
check("passwordless_gate", sp.looks_like_login_wall("Sign in required\nContinue as Pat"))
check("federated_gate", sp.looks_like_login_wall("Sign in with Google"))
check("expired_session", sp.looks_like_login_wall("Your session has expired. Log in"))
check("public_link", not sp.looks_like_login_wall("Sign in | Help | Read the public guide"))

# Login wall detection.
check("login_wall", sp.looks_like_login_wall("Sign in to continue\nEmail\nPassword\n[Sign in]"))
check("no_login_wall_when_signed_in", not sp.looks_like_login_wall("Signed in as alex@example.test\nSign in\nPassword"))

print("\n%d failures" % len(fails))
sys.exit(1 if fails else 0)
