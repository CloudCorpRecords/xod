"""
browser_run: deterministic long-form browser runs for Xod (AGE-99).

The mission engine (browser_sandbox.run_browser_mission) is an LLM loop capped at
MISSION_MAX_STEPS and aimed at one goal on one surface. This module is the other
shape the owner asked for: a scripted run that chains many browser tasks in one go,
across several tabs, where every step is verified against the live page before
the run moves on, and a missed step is recovered by re-reading state and changing
strategy, never by blindly repeating the call that just failed.

A run is a list of step dicts:

  {"action": "navigate", "url": "https://example.org", "expect": {"url_contains": "example"}}
  {"action": "open_tab", "url": "..."}            open a tab and move the claim to it
  {"action": "switch_tab", "tab": {"index": 1}}   or {"url_contains": ...} / {"title_contains": ...} / {"id": ...}
  {"action": "close_tab", "tab": {"index": 2}}
  {"action": "click", "target": "Sign in", "expect": {"text_contains": "Welcome"}}
  {"action": "type", "selector": "#q", "text": "hello", "press_enter": true}
  {"action": "fill", "fields": [{"selector": "#name", "value": "Ada"}]}
  {"action": "scroll", "direction": "down", "amount": 600}   or {"to_selector": "#footer"}
  {"action": "press_key", "key": "Enter"}  # or Shift+Tab, Ctrl+A in a text field
  {"action": "wait", "target": "#results"}        or {"seconds": 2}
  {"action": "extract", "name": "headline"}       page text stored under this name in the run record
  {"action": "assert", "expect": {...}}          verification only, no action

expect keys: url_contains, title_contains, text_contains, selector (must be visible for hover, otherwise must exist),
value_equals {"selector": ..., "value": ...}. A step without an explicit expect
gets the default landing check for its action (a typed field is read back, a tab
switch must show the resolved tab active, a navigation must land on its URL).

Recovery ladder per step (each rung re-reads live state first, and the run record
keeps every attempt):
  1. settle: wait briefly, re-verify. Pages often land late.
  2. re-pin: if the active tab drifted from the claimed tab, switch back, retry once.
  3. alternate strategy: a click that missed is retried through the indexed
     element map (observe + interact_by_index); a type that did not stick is
     retried through interact_by_index; a navigation is re-issued after the
     state read. The identical failed call is never repeated back to back.

The run holds the sandbox tab claim for its whole length and serializes with
missions through the same lock, so a run and a mission never drive the browser
at the same time. The claim is released when the run ends, pass or fail.
"""
import asyncio
import json
import time
from urllib.parse import urlsplit
from typing import Any, Dict, List, Optional

ACTIONS = ("navigate", "open_tab", "switch_tab", "close_tab", "click", "type",
           "fill", "scroll", "press_key", "wait", "extract", "recall", "assert",
           "hover", "select", "check", "uncheck", "drag_and_drop", "dialog", "upload")


class StepFailed(Exception):
    pass


def _ok(res: Any) -> bool:
    return isinstance(res, dict) and bool(res.get("success", True)) and "error" not in res


async def page_state(sb) -> Dict[str, Any]:
    """Live state, read fresh: tab list, which tab is active, where it sits."""
    tabs_res = await sb.manage_tabs("list")
    if not _ok(tabs_res) or not isinstance(tabs_res.get("tabs"), list):
        raise StepFailed("Could not read the live browser tabs.")
    tabs = tabs_res["tabs"]
    active_id = tabs_res.get("active_tab_id") if isinstance(tabs_res, dict) else None
    active = next((t for t in tabs if t.get("id") == active_id), None)
    return {
        "url": (active or {}).get("url", sb.current_url),
        "title": (active or {}).get("title", sb.current_title),
        "active_tab_id": active_id,
        "claimed_tab_id": getattr(sb, "claimed_tab_id", None),
        "tab_count": len([t for t in tabs if t.get("type") == "page"]),
        "tabs": tabs,
    }


async def _field_matches(sb, selector: str, expected) -> bool:
    from app.services.browser_sandbox import _JS_DEEP_QUERY_HELPERS, _JS_FIELD_VALUE
    res = await sb.evaluate_js(
        f"(() => {{ {_JS_DEEP_QUERY_HELPERS} {_JS_FIELD_VALUE} "
        f"const el = __xodQuerySelector({json.dumps(selector)})?.el; "
        f"return !!el && (inputValue(el) ?? el.textContent) === expectedInput(el, {json.dumps(expected)}); }})()"
    )
    return isinstance(res, dict) and bool(res.get("success")) and res.get("result") is True


async def page_text(sb) -> str:
    """The page's readable text. extract_content spreads its JS result, so the text
    lives under text_preview (older callers used content); check every known key."""
    content = await sb.extract_content()
    if not isinstance(content, dict):
        return ""
    for key in ("text_preview", "content", "text", "markdown"):
        if content.get(key):
            return content[key]
    return ""


def _expect_error(expect) -> str:
    if not isinstance(expect, dict) or not expect:
        return "a check needs an expectation"
    allowed = {"url_contains", "title_contains", "text_contains", "selector", "value_equals"}
    if set(expect) - allowed:
        return "unsupported expectation"
    if any(not isinstance(v, str) or not v.strip() for k, v in expect.items() if k != "value_equals"):
        return "empty expectation"
    if "value_equals" in expect:
        ve = expect["value_equals"]
        if (not isinstance(ve, dict) or not isinstance(ve.get("selector"), str)
                or not ve["selector"].strip() or not isinstance(ve.get("value"), str)):
            return "invalid field expectation"
    return ""


async def check_expect(sb, expect: Dict[str, Any], state: Dict[str, Any], *, visible=False) -> (bool, str):
    """Verify an expect dict against live state. Returns (landed, detail)."""
    error = _expect_error(expect)
    if error:
        return False, error
    if "url_contains" in expect and expect["url_contains"] not in (state.get("url") or ""):
        return False, f"url {state.get('url')!r} does not contain {expect['url_contains']!r}"
    if "title_contains" in expect and expect["title_contains"] not in (state.get("title") or ""):
        return False, f"title {state.get('title')!r} does not contain {expect['title_contains']!r}"
    if "text_contains" in expect:
        text = await page_text(sb)
        if expect["text_contains"] not in text:
            return False, f"page text does not contain {expect['text_contains']!r}"
    if "selector" in expect:
        from app.services.browser_sandbox import _JS_DEEP_QUERY_HELPERS
        selector = json.dumps(expect["selector"])
        # Hover menus are often already in the DOM, collapsed until opened.
        query = f"!!__xodQuerySelector({selector})"
        if visible:
            from app.services.browser_sandbox import _visible_selector_js
            query = _visible_selector_js(expect["selector"])
        present = await sb.evaluate_js(f"(() => {{ {_JS_DEEP_QUERY_HELPERS} return {query}; }})()")
        if not (isinstance(present, dict) and present.get("result") is True):
            return False, f"selector {expect['selector']!r} not {'visible' if visible else 'present'}"
    if "value_equals" in expect:
        ve = expect["value_equals"] or {}
        if not await _field_matches(sb, ve["selector"], ve["value"]):
            return False, f"field {ve['selector']!r} did not match the expected value"
    return True, "expectation met"


def reached_url(want: str, got: str) -> bool:
    """Compare parsed destinations, never a substring of a host, path or query."""
    if not want or not got:
        return False
    try:
        target, actual = urlsplit(want), urlsplit(got)
    except ValueError:
        return False
    return (target.scheme == actual.scheme and target.netloc.lower() == actual.netloc.lower()
            and target.path.rstrip("/") == actual.path.rstrip("/") and target.query == actual.query
            and (not target.fragment or target.fragment == actual.fragment))


async def _default_check(sb, step: Dict[str, Any], before: Dict[str, Any],
                         state: Dict[str, Any], result: Dict[str, Any]) -> (bool, str):
    """The landing check a step gets when it carries no explicit expect."""
    action = step["action"]
    if action == "navigate":
        want = step.get("url", "")
        got = state.get("url") or ""
        if not reached_url(want, got):
            return False, f"navigated to {got!r}, want {want!r}"
        return True, "landed on the target URL"
    if action == "assert":
        return False, "assert requires a nonempty expectation"
    if action in ("open_tab", "switch_tab", "close_tab"):
        pages = {t["id"] for t in state["tabs"] if t.get("type") == "page" and t.get("id")}
        want = step.get("_resolved")
        if action == "close_tab":
            if not want or not pages or want in pages:
                return False, "Could not verify that the selected tab closed."
            return True, "target tab closed"
        if action == "open_tab":
            if not want or any(t.get("id") == want for t in before["tabs"]):
                return False, "No new tab identifier was confirmed."
        if want not in pages or state.get("active_tab_id") != want:
            return False, "The requested tab is not active."
        return True, "target tab active"
    if action == "type":
        if not await _field_matches(sb, step.get("selector", ""), step.get("text")):
            return False, "field did not retain the typed text"
        return True, "field value read back"
    if action == "fill":
        if step.get("submit_index") is not None:
            return False, "Submit dispatched without a verified receipt."
        if (result.get("filled_summary") or {}).get("verified"):
            return True, "all field values verified together"
        for f in step.get("fields", []):
            if f.get("selector") and "value" in f:
                if not await _field_matches(sb, f["selector"], f["value"]):
                    return False, f"field {f['selector']!r} did not retain its value"
        return True, "all field values read back"
    if action == "extract":
        # An extract taken while the page is still loading captures an empty
        # or shell-only snapshot and used to count as landed. The landing is
        # the page text actually being there when re-read.
        text = await page_text(sb)
        if not text.strip():
            return False, "page text still empty on re-read (page still loading)"
        return True, f"page text read back ({len(text)} chars)"
    return True, "action reported success and state was re-read"


async def _resolve_tab(sb, spec: Any, state: Dict[str, Any]) -> Optional[str]:
    tabs = [t for t in state.get("tabs", []) if t.get("type") == "page"]
    if type(spec) is int:
        spec = {"index": spec}
    if not isinstance(spec, dict):
        return None
    if spec.get("index") is not None:
        raw = str(spec["index"])
        if not raw.isascii() or not raw.isdecimal() or len(raw) > 6 or int(raw) >= len(tabs):
            return None
        tabs = [tabs[int(raw)]]
    elif not any(spec.get(k) for k in ("id", "title_contains", "url_contains")):
        return None
    if spec.get("id"):
        tabs = [t for t in tabs if t.get("id") == spec["id"]]
    for key in ("title", "url"):
        needle = spec.get(key + "_contains")
        if needle:
            if not isinstance(needle, str) or not needle.strip():
                return None
            tabs = [t for t in tabs if needle in (t.get(key) or "")]
    return tabs[0].get("id") if len(tabs) == 1 else None


async def _do_action(sb, step: Dict[str, Any], state: Dict[str, Any],
                     extracts: Dict[str, Any], strategy: str = "primary") -> Dict[str, Any]:
    """Perform one step's action once. Returns the primitive's result dict."""
    action = step["action"]
    if action == "navigate":
        return await sb.navigate(step["url"])
    if action == "open_tab":
        result = await sb.manage_tabs("new", url=step.get("url", "about:blank"))
        step["_resolved"] = (result.get("tab") or {}).get("id")
        return result
    if action == "switch_tab":
        tab_id = await _resolve_tab(sb, step.get("tab"), state)
        if not tab_id:
            raise StepFailed(f"no tab matches {step.get('tab')!r}")
        res = await sb.manage_tabs("switch", target_id=tab_id)
        res["resolved_tab_id"] = tab_id
        return res
    if action == "close_tab":
        tab_id = await _resolve_tab(sb, step.get("tab"), state)
        if not tab_id:
            raise StepFailed(f"no tab matches {step.get('tab')!r}")
        return await sb.manage_tabs("close", target_id=tab_id)
    if action == "click":
        if strategy == "alternate":
            target = (step.get("target") or "").strip()
            if target.startswith(("#", ".", "[")):
                return await sb.interact_by_index(selector=target, action="click")
            # Resolve the whole page, including frames and shadow roots. A
            # truncated numbered list can hide a second equally good match.
            return await sb.interact_by_index(text_target=target, action="click")
        return await sb.click(step["target"])
    if action == "type":
        if strategy == "alternate":
            return await sb.interact_by_index(selector=step["selector"], action="type",
                                              text=step["text"],
                                              press_enter=bool(step.get("press_enter")),
                                              clear_first=True)
        return await sb.type_text(step["selector"], step["text"],
                                  press_enter=bool(step.get("press_enter")), clear_first=True)
    if action == "fill":
        kwargs = {"receipt": step["expect"]} if step.get("submit_index") is not None else {}
        return await sb.fill_form(step.get("fields", []), submit_index=step.get("submit_index"), **kwargs)
    if action == "scroll":
        return await sb.scroll(direction=step.get("direction", "down"),
                               amount=int(step.get("amount", 500)),
                               to_selector=step.get("to_selector"))
    if action == "press_key":
        from app.services.browser_sandbox import _planned_key
        key = _planned_key(step)
        if not key:
            return {"success": False, "retryable": False, "error": "Provide one key string, e.g. Ctrl+A."}
        return await sb.press_key(key)
    if action == "wait":
        if step.get("target"):
            return await sb.wait_for_selector(step["target"],
                                              timeout_sec=float(step.get("timeout_sec", 8.0)))
        await asyncio.sleep(float(step.get("seconds", 1.0)))
        return {"success": True, "waited": step.get("seconds", 1.0)}
    if action == "extract":
        text = await page_text(sb)
        extracts[step.get("name", "extract")] = text
        return {"success": True, "chars": len(text)}
    if action == "recall":
        from app.services import longform_context
        query = str(step.get("query") or "")
        budget = int(step.get("budget_tokens") or step.get("budget") or 1500)
        session_id = step.get("session_id") or extracts.get("__longform_session__")
        recalled = longform_context.recall(query, budget_tokens=budget, session_id=session_id)
        text = recalled.get("text") or ""
        extracts[step.get("name", "recall")] = text
        return {
            "success": True,
            "chars": len(text),
            "tokens_used": recalled.get("tokens_used", 0),
            "chunks": recalled.get("chunks", 0),
        }
    if action == "hover":
        return await sb.hover(step["target"])
    if action == "select":
        return await sb.select_option(step["selector"], step["value"])
    if action == "check":
        return await sb.set_checkbox(step["selector"], True)
    if action == "uncheck":
        return await sb.set_checkbox(step["selector"], False)
    if action == "drag_and_drop":
        return await sb.drag_and_drop(step["source"], step["target"])
    if action == "dialog":
        return sb.set_next_dialog(accept=bool(step.get("accept", True)), prompt_text=step.get("prompt_text"))
    if action == "upload":
        return await sb.upload_file(step.get("file_paths") or [], selector_or_index=step.get("selector"))
    if action == "assert":
        return {"success": True}
    raise StepFailed(f"unknown action {action!r}")


async def _verify(sb, step: Dict[str, Any], before: Dict[str, Any],
                  result: Dict[str, Any]) -> (bool, str, Dict[str, Any]):
    """Verify a step's landing. Exception-safe by contract: a state read or a
    check that times out (a busy page, a socket mid-navigation) is a miss with
    its cause recorded, never an exception that kills the run."""
    try:
        state = await page_state(sb)
    except Exception as e:
        return False, f"state read failed: {type(e).__name__}: {e}", dict(before)
    try:
        if step["action"] in ("open_tab", "switch_tab", "close_tab"):
            ok, detail = await _default_check(sb, step, before, state, {})
            if not ok or not step.get("expect"):
                return ok, detail, state
        if step.get("expect"):
            ok, detail = await check_expect(sb, step["expect"], state, visible=step["action"] == "hover")
        else:
            ok, detail = await _default_check(sb, step, before, state, result)
    except Exception as e:
        return False, f"verification error: {type(e).__name__}: {e}", state
    return ok, detail, state


async def _recheck(sb, step: Dict[str, Any], before: Dict[str, Any],
                   state: Dict[str, Any]) -> (bool, str):
    """The settle rung's bare re-check, with the same exception contract as
    _verify: a timed-out read is a miss, not a crash."""
    try:
        if step["action"] in ("open_tab", "switch_tab", "close_tab"):
            ok, detail = await _default_check(sb, step, before, state, {})
            if not ok or not step.get("expect"):
                return ok, detail
        if step.get("expect"):
            return await check_expect(sb, step["expect"], state, visible=step["action"] == "hover")
        # A readable tab alone cannot prove a failed primitive succeeded.
        if step["action"] == "wait" and step.get("target"):
            return await check_expect(sb, {"selector": step["target"]}, state)
        if step["action"] not in {"navigate", "open_tab", "close_tab", "type", "fill", "extract"}:
            return False, "no independent evidence of success"
        return await _default_check(sb, step, before, state, {})
    except Exception as e:
        return False, f"verification error: {type(e).__name__}: {e}"


def _receipt_expression(expect):
    from app.services.browser_sandbox import _JS_DEEP_QUERY_HELPERS, _JS_FIELD_VALUE, _JS_FORM_RECEIPT
    return ("(() => {" + _JS_DEEP_QUERY_HELPERS + _JS_FIELD_VALUE + _JS_FORM_RECEIPT
            + "return __xodReceipt(" + json.dumps(expect) + ");})()")


async def _wait_form_receipt(sb, expect, initial, wrong_tab, attempts, *, strategy="primary"):
    """Only observe after dispatch. A failed read never authorizes another click."""
    expression = _receipt_expression(expect)
    state = initial
    try:
        async with asyncio.timeout(12):
            for delay in (0, .25, .5, 1, 1.5, 2, 2, 2):
                if delay:
                    await asyncio.sleep(delay)
                attempt = {"strategy": "receipt-read" if delay else strategy, "verified": False}
                attempts.append(attempt)
                try:
                    state = await page_state(sb)
                    if wrong_tab(state):
                        return False, "Lost the original tab before reading the receipt.", state
                    reply = await sb.evaluate_js(expression)
                    state = await page_state(sb)
                    if wrong_tab(state):
                        return False, "Tab changed while reading the receipt.", state
                    if _ok(reply) and reply.get("result") is True:
                        attempt["verified"] = True
                        return True, "Verified a new receipt in the original tab.", state
                    if not _ok(reply) or reply.get("result") is not False:
                        attempt["error"] = "Receipt unavailable"
                except Exception as exc:
                    attempt["error"] = type(exc).__name__
    except TimeoutError:
        attempts.append({"strategy": "receipt-read", "error": "Timed out"})
    return False, "No new confirmation observed. Check the site before retrying.", state


async def _run_step(sb, step: Dict[str, Any], extracts: Dict[str, Any],
                    max_recoveries: int, expected_tab=None) -> Dict[str, Any]:
    rec: Dict[str, Any] = {"action": step.get("action"), "attempts": []}
    try:
        before = await page_state(sb)
    except Exception as e:  # even the opening state read can time out on a busy browser
        rec["attempts"].append({"strategy": "primary",
                                "error": f"state read failed: {type(e).__name__}: {e}"})
        rec["status"] = "failed"
        rec["detail"] = f"state read failed: {type(e).__name__}: {e}"
        rec["url_before"] = rec["url_after"] = None
        rec["title_after"] = None
        rec["active_tab_id"] = None
        return rec
    rec["url_before"] = before.get("url")

    # Freeze positional and partial matches before another tab can reorder the list.
    step = dict(step)
    step.pop("_resolved", None)
    if step["action"] in ("switch_tab", "close_tab"):
        selected = await _resolve_tab(sb, step.get("tab"), before)
        if not selected or (step["action"] == "close_tab" and before["tab_count"] < 2):
            rec.update(status="failed", detail="No unique matching tab or cannot close the only tab.")
            return rec
        step.update(tab={"id": selected}, _resolved=selected)
        observed_url = next(t.get("url") for t in before["tabs"] if t.get("id") == selected)

    click = step["action"] == "click"
    one_shot_click = click and (
        step.get("once") or any(word in str(step.get("target", "")).lower()
                                for word in ("submit", "send", "pay", "purchase", "place order", "delete", "save"))
    )

    submission = step["action"] == "fill" and step.get("submit_index") is not None
    if step["action"] == "fill":
        # Never recover a failed preflight by matching the page without dispatch.
        rec["retryable"] = False
    original_owner = getattr(sb, "claim_owner", None)

    def wrong_tab(state):
        if (submission or click) and (not before.get("active_tab_id")
                           or state.get("active_tab_id") != before["active_tab_id"]
                           or getattr(sb, "claim_owner", None) != original_owner
                           or state.get("claimed_tab_id") != before.get("claimed_tab_id")
                           or not any(t.get("type") == "page" and t.get("id") == before["active_tab_id"]
                                      for t in state["tabs"])):
            return True
        if step["action"] in ("switch_tab", "close_tab", "open_tab"):
            return False
        if expected_tab:
            return (state.get("active_tab_id") != expected_tab or state.get("claimed_tab_id") != expected_tab
                    or not any(t.get("id") == expected_tab for t in state.get("tabs", [])))
        return one_shot_click and before.get("active_tab_id") != state.get("active_tab_id")

    async def attempt(strategy: str) -> (bool, str, Dict[str, Any]):
        try:
            state = await page_state(sb)
        except Exception as e:
            rec["attempts"].append({"strategy": strategy,
                                    "error": f"state read failed: {type(e).__name__}: {e}"})
            return False, f"state read failed: {type(e).__name__}: {e}", before
        try:
            if expected_tab and (state.get("claimed_tab_id") != expected_tab or
                                 not any(t.get("id") == expected_tab and t.get("type") == "page"
                                         for t in state["tabs"])):
                rec["retryable"] = False
                raise StepFailed("The working tab was closed or released before dispatch.")
            if wrong_tab(state):
                rec["retryable"] = False
                raise StepFailed("Tab changed before the action.")
            if step["action"] in ("switch_tab", "close_tab") and not any(
                    t.get("id") == selected and t.get("url") == observed_url for t in state["tabs"]):
                rec["retryable"] = False
                raise StepFailed("The selected tab changed before dispatch.")
            if submission:
                expect = step.get("expect")
                if not expect:
                    raise StepFailed("Specify a receipt to verify after submitting the form.")
                error = _expect_error(expect)
                if error:
                    raise StepFailed(error)
            if click and "expect" in step:
                # Require a transition on this page. A pre-existing receipt cannot
                # distinguish a new action from one the user already completed.
                rec["retryable"] = False
                error = _expect_error(step["expect"])
                if error:
                    raise StepFailed(error)
                prior = await sb.evaluate_js(_receipt_expression(step["expect"]))
                current = await page_state(sb)
                if wrong_tab(current) or current.get("url") != before.get("url"):
                    raise StepFailed("The click target changed during verification.")
                if not _ok(prior) or type(prior.get("result")) is not bool:
                    raise StepFailed("Could not check the page before clicking.")
                if prior["result"]:
                    raise StepFailed("Confirmation already visible. No click sent.")
                rec.pop("retryable", None)
            result = await _do_action(sb, step, state, extracts, strategy)
        except StepFailed as e:
            rec["attempts"].append({"strategy": strategy, "error": str(e)})
            return False, str(e), state
        except Exception as e:
            if click:
                rec["retryable"] = False
            rec["attempts"].append({"strategy": strategy, "error": f"{type(e).__name__}: {e}"})
            return False, str(e), state
        if click and (_ok(result) or (isinstance(result, dict) and result.get("outcome") == "UNKNOWN")):
            # Any selector can trigger a write. Once dispatched, every recovery
            # attempt must be an observation, including for generic IDs.
            rec["retryable"] = False
            if step.get("expect"):
                return await _wait_form_receipt(sb, step["expect"], state, wrong_tab,
                                                rec["attempts"], strategy=strategy)
        if not _ok(result):
            if click and (strategy != "primary" or not isinstance(result, dict) or result.get("outcome") != "NOT_SENT"):
                # Only a confirmed pre-dispatch miss can try an alternate locator.
                rec["retryable"] = False
            if isinstance(result, dict) and (result.get("outcome") == "UNKNOWN" or result.get("retryable") is False):
                rec["retryable"] = False
            rec["attempts"].append({"strategy": strategy, "result": str(result)[:300]})
            return False, f"action reported failure: {str(result)[:200]}", state
        if submission:
            if not (result.get("filled_summary") or {}).get("submitted"):
                return False, "No submission dispatch confirmed.", state
            return await _wait_form_receipt(sb, step["expect"], state, wrong_tab, rec["attempts"])
        ok, detail, after = await _verify(sb, step, before, result)
        if wrong_tab(after):
            rec["retryable"] = False
            ok, detail = False, "Cannot verify an action on a different tab."
        rec["attempts"].append({"strategy": strategy, "verified": ok, "detail": detail})
        return ok, detail, after

    ok, detail, after = await attempt("primary")
    rungs = 0
    while not ok and rungs < max_recoveries and rec.get("retryable", True):
        rungs += 1
        # Rung 1: settle and re-verify only. The action may have landed late.
        await asyncio.sleep(0.8)
        try:
            state_now = await page_state(sb)
        except Exception as e:  # a timed-out read is a miss; fall back to the last known state
            rec["attempts"].append({"strategy": "settle-recheck",
                                    "error": f"state read failed: {type(e).__name__}: {e}"})
            state_now = after
            ok2 = False
        else:
            if wrong_tab(state_now):
                break
            # A definite miss cannot claim credit for an unrelated page change.
            if click:
                ok2 = False
            else:
                ok2, detail2 = await _recheck(sb, step, before, state_now)
        if ok2:
            rec["attempts"].append({"strategy": "settle-recheck", "verified": True, "detail": detail2})
            ok, detail, after = True, f"landed late ({detail2})", state_now
            break
        # A dispatch may have committed even if its receipt was lost. An
        # uncertain submission must not be repeated just to obtain evidence.
        if (step.get("submit_index") is not None or step.get("press_enter")
                or step["action"] in ("press_key", "upload", "dialog", "close_tab", "open_tab", "switch_tab")
                or one_shot_click or (step["action"] == "click" and "error" in rec["attempts"][0])):
            if not ok:
                detail = "Could not verify delivery. Stopped before repeating the action. " + detail
            break
        # Rung 2: re-pin the claim if the active tab drifted, then retry once.
        claimed = getattr(sb, "claimed_tab_id", None)
        if claimed and state_now.get("active_tab_id") != claimed:
            try:
                await sb.manage_tabs("switch", target_id=claimed)
            except Exception as e:  # re-pin failed; the alternate rung still gets its turn
                rec["attempts"].append({"strategy": "repin",
                                        "error": f"{type(e).__name__}: {e}"})
                ok, detail, after = await attempt("alternate")
                if ok:
                    break
                continue
            ok, detail, after = await attempt("primary-after-repin")
            if ok:
                break
            continue
        # Rung 3: alternate strategy (indexed click / indexed type / fresh navigate).
        ok, detail, after = await attempt("alternate")
        if ok:
            break

    if ok and step.get("action") == "extract":
        # The snapshot taken during the action can predate the page settling
        # (a fresh tab, a client-rendered page). Store the text as it reads
        # now that the step has landed, not the early capture.
        settled_text = None
        try:
            settled_text = await page_text(sb)
            if not settled_text.strip():
                ok, detail = False, "page became empty before evidence could be saved"
            extracts[step.get("name", "extract")] = settled_text
            lf_sid = extracts.get("__longform_session__")
            if lf_sid and settled_text.strip():
                from app.services import longform_context
                ing = longform_context.ingest_text(
                    settled_text,
                    kind="browser_extract",
                    title=f"{step.get('name', 'extract')} ({after.get('url') or ''})",
                    session_id=lf_sid,
                )
                rec["longform_source"] = ing.get("source_id")
                rec["longform_chunks"] = ing.get("chunks")
        except Exception as exc:
            if settled_text is None:
                ok, detail = False, "final evidence read failed: " + type(exc).__name__
                extracts.pop(step.get("name", "extract"), None)
            else:
                rec["longform_error"] = type(exc).__name__
    rec["status"] = "landed" if ok and len(rec["attempts"]) == 1 else ("recovered" if ok else "failed")
    rec["detail"] = detail
    rec["url_after"] = after.get("url")
    rec["title_after"] = after.get("title")
    rec["active_tab_id"] = after.get("active_tab_id")
    return rec


async def run_browser_steps(sb, steps: List[Dict[str, Any]], owner: str = "browser-run",
                            stop_on_failure: bool = True, max_recoveries: int = 2,
                            claim: bool = True, longform_session: Optional[str] = None, *, selected_tab=None) -> Dict[str, Any]:
    """Runs a scripted long-form browser run with per-step verification and recovery.
    Serializes with missions through the sandbox mission lock and holds the tab claim
    for the whole run. When longform_session is provided, every landed extract is
    automatically indexed into longform.db for budgeted recall at scale."""
    if getattr(sb, "_mission_lock", None) is None:
        sb._mission_lock = asyncio.Lock()
    async with sb._mission_lock:
        return await _run_steps_unlocked(sb, steps, owner, stop_on_failure, max_recoveries, claim, longform_session, selected_tab)


async def _run_steps_unlocked(sb, steps, owner, stop_on_failure, max_recoveries, claim, longform_session=None, selected_tab=None):
    started = time.time()
    record: Dict[str, Any] = {
        "run_id": f"run_{int(started * 1000)}",
        "owner": owner,
        "status": "running",
        "steps": [],
        "extracts": {},
        "started_at": time.strftime("%H:%M:%S"),
    }
    if longform_session:
        record["longform_session"] = longform_session
        record["extracts"]["__longform_session__"] = longform_session
    claim_res = None
    try:
        if claim:
            # Warm the browser first: a cold start can restart it mid-first-navigation,
            # and a claim taken before that restart points at a tab that no longer exists.
            try:
                await sb.ensure_browser_running()
            except Exception:
                pass
            if getattr(sb, "claimed_tab_id", None):
                record.update(status="failed", final_answer="The browser is reserved by another task.")
                return record
            if selected_tab and sb.active_tab_id != selected_tab:
                record.update(status="failed", final_answer="Tab changed while waiting. Inspect the intended tab again.")
                return record
            claim_res = await sb.claim_tab(tab_id=selected_tab, owner=owner) if selected_tab else await sb.claim_tab(owner=owner)
            record["claim"] = claim_res
            if not _ok(claim_res):
                record["status"] = "failed"
                record["final_answer"] = f"could not claim a tab: {claim_res}"
                return record
        expected = getattr(sb, "claimed_tab_id", None)
        for i, step in enumerate(steps):
            if not isinstance(step, dict) or step.get("action") not in ACTIONS:
                record["steps"].append({"action": step.get("action") if isinstance(step, dict) else None,
                                        "status": "failed", "detail": "unknown action"})
                if stop_on_failure:
                    break
                continue
            reclaimed = False
            if claim:
                held = getattr(sb, "claimed_tab_id", None)
                # After deliberately closing our own tab, allow only an explicit next destination.
                explicit = expected is None and step["action"] in ("switch_tab", "open_tab")
                if not held and expected:
                    try:
                        restored = await sb.claim_tab(tab_id=expected, owner=owner)
                        reclaimed = _ok(restored) and sb.claimed_tab_id == expected
                    except Exception:
                        reclaimed = False
                if (held and (held != expected or getattr(sb, "claim_owner", owner) != owner)
                        or not held and not reclaimed and not explicit):
                    record["steps"].append(dict(step_num=i+1, action=step["action"], status="failed",
                                                attempts=[], detail="Working tab unavailable. Select a tab to continue."))
                    break
            rec = await _run_step(sb, step, record["extracts"], max_recoveries, expected if claim else None)
            if claim and rec["status"] != "failed":
                if step["action"] in ("switch_tab", "open_tab"):
                    expected = rec["active_tab_id"]
                elif step["action"] == "close_tab" and not sb.claimed_tab_id:
                    expected = None
            rec["step_num"] = i + 1
            if reclaimed:
                rec["reclaimed"] = True
            record["steps"].append(rec)
            if rec["status"] == "failed" and (stop_on_failure or rec.get("retryable") is False):
                break
        landed = sum(1 for s in record["steps"] if s["status"] in ("landed", "recovered"))
        record["steps_landed"] = landed
        record["steps_total"] = len(steps)
        record["status"] = "completed" if landed == len(steps) and len(record["steps"]) == len(steps) else "incomplete"
        try:
            final_state = await page_state(sb)
        except Exception:  # the run record stands even if the last state read times out
            final_state = {}
        record["final_url"] = final_state.get("url")
        record["final_title"] = final_state.get("title")
        record["final_tabs"] = [{"id": t.get("id"), "title": t.get("title"), "url": t.get("url")}
                                for t in final_state.get("tabs", []) if t.get("type") == "page"]
        return record
    finally:
        record["extracts"].pop("__longform_session__", None)
        if claim and _ok(claim_res) and getattr(sb, "claim_owner", owner) == owner:
            try:
                sb.release_tab_claim()
            except Exception:
                pass
        record["secs"] = round(time.time() - started, 1)
