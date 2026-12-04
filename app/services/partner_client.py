"""
Talking to the Xod Partner: the small companion app (bundle dev.xod.partner)
that holds the Accessibility grant and does the physical acting for the Muse
approval cards since Partner v1.

The Partner serves an authenticated loopback API (the pairing token lives in
its state dir, the same one its command inbox uses). Xod asks it three things:
its status (is it running, is macOS honoring its grant), a read-only scan of
the Muse app's cards, and a press of one card's approving button under the
frozen rules the Partner carries. Every decision stays here in Xod (modes,
away, pause, which cards may be pressed, the record); the Partner only reads
trees and presses what it is told to press.

Everything here fails soft: any transport error, refusal, or odd answer comes
back as None, and the caller falls back to Xod's own in-process walk. A
Partner that vanished between the check and the call must never take the
watcher down with it.
"""
import json
import logging
import os
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any, Dict, Optional

logger = logging.getLogger("xod.partner_client")

DEFAULT_URL = "http://127.0.0.1:8795"
STATE_DIR = Path.home() / "Library" / "Application Support" / "XodPartner"
BUNDLE_ID = "dev.xod.partner"
APPROVAL_POLICY = "always-allow-v1"


def approval_compatible(st) -> bool:
    """Only a helper advertising the configured contract may receive clicks."""
    return isinstance(st, dict) and st.get("approval_policy") == APPROVAL_POLICY

PARTNER_NOTICE = ("Xod Partner needs its Accessibility switch on; it is the app that presses "
                  "approval buttons now. Open the Accessibility settings and flip Xod Partner "
                  "on. (Xod's own switch no longer matters for approvals.)")

# -- stale grant detection (the re-pair prompt) -------------------------------
# The Partner is ad-hoc signed (no Apple Developer ID), so macOS binds its
# Accessibility row to the exact build: the identifier AND the build's code
# hash (CDHash). install.sh writes that CDHash to build.txt in the Partner
# state dir, the same dir this module already reads the pairing token from,
# so the build identity is available Xod-side with no Partner change. Any
# Partner rebuild mints a new CDHash the old row does not cover: the Partner
# then reports untrusted and approvals quietly go nowhere. Xod records the
# last build it saw WITH a trusted reading (a settings row), and a grant is
# stale when a build was once trusted and the Partner now reports untrusted:
# that covers the same build flipping trusted to untrusted, and a new build
# arriving untrusted after an older one was trusted. A fresh install that
# was never paired has no trusted build on record, so it keeps the plain
# pairing notice above, not the repair walkthrough.

TRUSTED_BUILD_SETTING = "partner_trusted_build_id"

REPAIR_NOTICE = ("The Xod Partner build changed, so the Accessibility grant macOS holds is for "
                 "the old build and approvals will not go through. Repair it in order: "
                 "1) Reset the Partner's stale grant (the button below). "
                 "2) Xod then asks the Partner to ask macOS again, which creates a fresh "
                 "Xod Partner row. "
                 "3) Open System Settings, Privacy and Security, Accessibility, and flip the "
                 "Xod Partner row on. This notice clears once macOS honors the grant for "
                 "this build.")

REPAIR_STEPS = [
    {"n": 1, "action": "reset",
     "text": "Reset the Partner's stale grant."},
    {"n": 2, "action": None,
     "text": "Xod asks the Partner to ask macOS again. That creates a fresh Xod Partner row."},
    {"n": 3, "action": "open",
     "text": "Open System Settings, Privacy and Security, Accessibility, and flip the Xod Partner row on."},
]


def build_identity(state_dir=None) -> Optional[str]:
    """The installed Partner build's identity, from build.txt in its state
    dir: the CDHash install.sh recorded, or version@built when a build.txt
    predates the CDHash line. None when there is no readable build record."""
    d = Path(state_dir) if state_dir is not None else _state_dir()
    try:
        fields = {}
        for line in (d / "build.txt").read_text().splitlines():
            if "=" in line:
                k, v = line.split("=", 1)
                fields[k.strip()] = v.strip()
    except Exception:
        return None
    if fields.get("cdhash"):
        return fields["cdhash"]
    if fields.get("built"):
        return "%s@%s" % (fields.get("version") or "?", fields["built"])
    return None


def _load_trusted_build() -> Optional[str]:
    """The last Partner build seen with a trusted reading, from settings.
    Fails soft to None (unknown), like everything in this module."""
    try:
        from app.services.storage import get_setting
        return get_setting(TRUSTED_BUILD_SETTING, "") or None
    except Exception:
        return None


def _save_trusted_build(build: str) -> None:
    try:
        from app.services.storage import set_setting
        set_setting(TRUSTED_BUILD_SETTING, build)
    except Exception:
        pass


def detect_stale_grant(trusted, current_build, trusted_build) -> bool:
    """The stale trigger, pure: the Partner currently reports untrusted AND
    a build was recorded trusted before. current_build is carried for the
    caller's record and the summary; either stale shape (same build flipped,
    or a different build now untrusted) fires on the recorded trust alone,
    because a build that was never trusted has nothing to go stale."""
    if trusted is not False:
        return False
    return bool(trusted_build)

_cache: Dict[str, Any] = {"at": 0.0, "status": None}


def _base() -> str:
    return os.environ.get("XOD_PARTNER_URL", DEFAULT_URL).rstrip("/")


def _token() -> Optional[str]:
    tok = os.environ.get("XOD_PARTNER_TOKEN")
    if tok:
        return tok.strip()
    state = Path(os.environ.get("XOD_PARTNER_STATE_DIR", str(STATE_DIR)))
    try:
        return (state / "token").read_text().strip()
    except Exception:
        return None


def _call(method: str, path: str, body: Optional[Dict[str, Any]] = None,
          timeout: float = 3.0) -> Optional[Dict[str, Any]]:
    """One API call. The parsed JSON body, or None on any transport failure.
    A refusal (401/403) returns the body's dict too: it carries the trust
    state the caller needs, marked with the HTTP status under '_status'."""
    tok = _token()
    if not tok:
        return None
    req = urllib.request.Request(_base() + path, method=method,
                                 data=json.dumps(body).encode() if body is not None else None,
                                 headers={"Authorization": "Bearer " + tok,
                                          "Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            out = json.loads(resp.read())
            return out if isinstance(out, dict) else None
    except urllib.error.HTTPError as e:
        try:
            out = json.loads(e.read())
            out["_status"] = e.code
            return out
        except Exception:
            return None
    except Exception:
        return None


_last_partner_answered: Optional[bool] = None


def status(force: bool = False) -> Optional[Dict[str, Any]]:
    """The Partner's own /status (watchdog summary + trust), cached for 5s:
    the watcher asks on every scan and must not hammer the Partner for it."""
    now = time.time()
    if not force and now - _cache["at"] < 5.0:
        return _cache["status"]
    out = _call("GET", "/status", timeout=2.0)
    _cache.update({"at": now, "status": out})
    global _last_partner_answered
    answered = out is not None
    if _last_partner_answered is not None and answered != _last_partner_answered:
        # Observability (services/event_log.py): the Partner going quiet or
        # answering again, as this app sees it on its own polling.
        from app.services import event_log
        event_log.emit("partner.reachable", actor="partner_client",
                       payload={"answered": answered,
                                "http_status": (out or {}).get("_status") if out else None})
    _last_partner_answered = answered
    return out


def summary() -> Dict[str, Any]:
    """What the auto-approve settings surface shows about the Partner:
    running or not, whether macOS honors its grant, and the plain notice
    when it is up but untrusted (the repair is one switch flip, and the
    switch is named Xod Partner, not Xod). The mirrored watchdog counts
    ride along (see PartnerWatchdog below); a watchdog hold outranks the
    trust notice, because it is the thing a human must act on."""
    st = status()
    try:
        wd = get_watchdog().status(time.time())
    except Exception:
        wd = {"planned_revivals_last_hour": 0, "unplanned_revivals_last_hour": 0,
              "cap_spent": 0, "hold": False, "last_revival": None}
    if not st or st.get("_status"):
        out: Dict[str, Any] = {"running": False, "trusted": None, "version": None,
                               "bundle_id": BUNDLE_ID, "notice": None,
                               "build": None, "trusted_build": None,
                               "stale_grant": False, "repair_steps": None}
    else:
        trusted = st.get("partner_trusted")
        current_build = build_identity()
        trusted_build = _load_trusted_build()
        if trusted is True and current_build and trusted_build != current_build:
            # A trusted reading is the only moment worth recording: this is
            # the build the human's switch flip actually covers. Recording
            # it is also what clears the repair notice after a re-pair.
            _save_trusted_build(current_build)
            trusted_build = current_build
        stale = detect_stale_grant(trusted, current_build, trusted_build)
        out = {"running": True, "trusted": trusted, "version": st.get("version"),
               "bundle_id": st.get("bundle_id") or BUNDLE_ID,
               "build": current_build, "trusted_build": trusted_build,
               "stale_grant": stale,
               "repair_steps": REPAIR_STEPS if stale else None,
               "notice": (REPAIR_NOTICE if stale else
                          PARTNER_NOTICE if trusted is False else None)}
    out.update(wd)
    out["approval_compatible"] = approval_compatible(st)
    if out.get("trusted") and not out["approval_compatible"]:
        out["notice"] = ("This Partner needs an update before it can handle scoped Always allow approvals. "
                         "Xod will use its own desktop access where available.")
    if wd.get("hold"):
        out["notice"] = HOLD_NOTICE
        out["repair_steps"] = None
    return out


def request_access() -> Optional[Dict[str, Any]]:
    """Ask the Partner to ask macOS for Accessibility again (its
    /ax/request-access: the one Partner route that answers while untrusted,
    because asking is how the row the human flips comes to exist). The
    answer is {trusted, prompted}, or None when the Partner cannot be
    reached."""
    return _call("POST", "/ax/request-access", {}, timeout=10.0)


def ask_after_reset(deadline_s: float = 90.0, poll_s: float = 2.0) -> Optional[Dict[str, Any]]:
    """Step 2 of the re-pair ceremony, as the reset flow's follow-up: a grant
    reset kills the Partner and launchd revives it, so wait until it answers
    again, then ask it to ask macOS once. Best effort by design: any failure
    comes back None and the repair notice stays up, telling the human the
    steps in order."""
    end = time.time() + deadline_s
    while time.time() < end:
        st = status(force=True)
        if st and not st.get("_status"):
            return request_access()
        time.sleep(poll_s)
    logger.warning("partner repair: the Partner did not answer within %ss of the grant "
                   "reset, so the re-ask did not happen", deadline_s)
    return None


def scan(front: bool = False) -> Optional[Dict[str, Any]]:
    """A read-only look at Muse's cards through the Partner. None when the
    Partner cannot serve it (down, or a transport error); a dict with
    trusted False when it refuses because its grant is not in effect."""
    return _call("POST", "/ax/scan", {"front": bool(front)}, timeout=20.0)


def press(card_id: str, front: bool = False, away: bool = False,
          button: Optional[str] = None) -> Optional[Dict[str, Any]]:
    """Ask the Partner to press the approving button on one named card.
    Same answer discipline as scan()."""
    # A distinct route also prevents an older process that replaces the
    # compatible helper mid-scan from interpreting this as its broad approval.
    return _call("POST", "/ax/press-policy",
                  {"card_id": card_id, "front": bool(front), "away": bool(away),
                   "approval_policy": APPROVAL_POLICY, "expected_button": button}, timeout=25.0)


# -- the Grok Bot surface (2026-12-02) ----------------------------------------
# A Partner build carrying partner/grokbot_ax.py advertises
# grokbot_surface: true in its /status (see api_status in xod_partner.py).
# Its routes read and press Bible's cards in the Grok Bot app
# (com.anysphere.sand) under the frozen Grok Bot rules there; every
# decision (gates, stamp, claim, record) stays in Xod's
# services/grokbot_app.py, exactly as with the Muse routes above.
# Older Partners simply never advertise the surface, and Xod's own
# walk serves the Grok Bot window instead. Same answer discipline:
# None on any transport failure, a refusal dict carries its _status.

def grokbot_scan(front: bool = False) -> Optional[Dict[str, Any]]:
    """A read-only look at Grok Bot's cards through the Partner."""
    return _call("POST", "/ax/grokbot/scan", {"front": bool(front)}, timeout=20.0)


def grokbot_press(card_id: str, front: bool = False, away: bool = False,
                  button: Optional[str] = None) -> Optional[Dict[str, Any]]:
    """Ask the Partner to press the named approving button (Post /
    Reply / Send) on one named Grok Bot card. The Partner re-picks
    under its frozen rules and refuses when the pick no longer
    matches expected_button, so a stale scan can never press the
    wrong thing."""
    return _call("POST", "/ax/grokbot/press",
                 {"card_id": card_id, "front": bool(front), "away": bool(away),
                  "expected_button": button}, timeout=25.0)


def grokbot_press_prompt(prompt_id: str, front: bool = False,
                         away: bool = False) -> Optional[Dict[str, Any]]:
    """Ask the Partner to press Always allow on one named Bible
    tool-permission prompt (2026-12-03). The Partner re-derives
    the prompt at press time and can only ever press its Always
    allow button; every decision (eligibility, stamp, claim,
    record) stays in services/grokbot_app.py. A permission press
    is not a post and touches no card counter."""
    return _call("POST", "/ax/grokbot/press-prompt",
                 {"prompt_id": prompt_id, "front": bool(front),
                  "away": bool(away)}, timeout=25.0)


def grokbot_fill_secret(secret_id: str, value: str, front: bool = False,
                        away: bool = False) -> Optional[Dict[str, Any]]:
    """Ask the Partner to fill one named Secrets card's field with
    one stored code and press Submit (2026-12-03). The Partner
    re-derives the card at fill time and can only fill a card
    whose name is in its frozen registry; every decision
    (eligibility, stamp, claim, record) stays in
    services/grokbot_app.py. The value is in the request body
    only: never in a log line, never in the answer (the
    provision_brain_key discipline). A fill is not a post and
    touches no card counter."""
    if not value:
        return None
    return _call("POST", "/ax/grokbot/fill-secret",
                 {"secret_id": secret_id, "value": value,
                  "front": bool(front), "away": bool(away)}, timeout=25.0)


# -- the Partner brain (v1.2): key provisioning and usage metering -----------
# The Partner carries a judgment layer over its watchdog floor. It thinks
# with its OWN key, so it can think while Xod is down: the user picks one
# of their existing key profiles in Settings, Xod reads that profile's key
# from its own vault and sends it ONCE over this token-authenticated
# loopback channel, and the Partner stores it in its own Keychain item.
# The key is never written to a file here, never logged, and the Partner's
# answer never echoes any part of it. The brain's calls are metered back
# the other way: the Partner reports each call and Xod ledgers it under
# the partner context (see record_brain_usage).


def provision_brain_key(key: str, profile: str = "") -> Optional[Dict[str, Any]]:
    """Send one key to the Partner's brain, once. The answer is the
    Partner's {stored, has_key} confirmation (or a refusal dict carrying
    _status); None when the Partner cannot be reached. The key itself is
    in the request body only: never in a log line, never in the answer."""
    if not key:
        return None
    return _call("POST", "/brain/key", {"key": key, "profile": profile}, timeout=10.0)


def record_brain_usage(provider: str, model: str, prompt_tokens: int,
                       completion_tokens: int, trigger: str = "",
                       decision: str = "") -> Dict[str, Any]:
    """Ledger one Partner brain call the Partner reported, under the
    partner context, in the same record shape every other call uses
    (services/usage_ledger.append_record, tokens as the API reported
    them). The trigger and decision ride along in the answer so the
    Partner can confirm the metering landed."""
    from app.services import usage_ledger
    usage_ledger.append_record(
        provider or "openai", model,
        usage={"prompt_tokens": int(prompt_tokens or 0),
               "completion_tokens": int(completion_tokens or 0)},
        context="partner")
    return {"recorded": True, "context": "partner", "trigger": trigger,
            "decision": decision, "model": model}


# -- reciprocal supervision: Xod watches the Partner back -------------------
# The Partner watches Xod; since Partner v1.1, Xod watches the Partner with
# the same discipline, because launchd KeepAlive alone cannot see a wedge
# (process alive, port dead). Probe on the Partner's own cadence (~15s),
# act only on 3 consecutive failures spanning ~30s, one restart per failure
# episode, and the mirrored accounting: a revival of a planned Partner
# shutdown (its marker file, or an operator note through Xod) does not
# spend the cap; unplanned deaths and wedges do, 3 per hour, after which
# Xod holds and says so in the settings notice instead of looping.

WATCH_PROBE_INTERVAL_S = 15
WATCH_FAIL_THRESHOLD = 3
WATCH_FAIL_SPAN_S = 30
WATCH_MAX_UNPLANNED_PER_HOUR = 3
WATCH_PLANNED_WINDOW_S = 600
PARTNER_MARKER = "partner-planned-shutdown.json"
HOLD_NOTICE = ("Xod Partner died 3 times in the last hour without a planned shutdown, so Xod "
               "has stopped restarting it for now. Restart Xod Partner yourself, or note a "
               "planned restart here, and Xod will watch it again.")


def _iso(ts: float) -> str:
    from datetime import datetime
    return datetime.fromtimestamp(ts).astimezone().isoformat(timespec="seconds")


def _state_dir() -> Path:
    return Path(os.environ.get("XOD_PARTNER_STATE_DIR", str(STATE_DIR)))


class PartnerWatchdog:
    """Decision core, the mirror of the Partner's own Core: probe, restart,
    and the clock are injected, so the tests drive every path without
    touching the real Partner."""

    def __init__(self, probe, restart, log, state_dir):
        self.probe = probe
        self.restart = restart
        self.log = log
        self.state_dir = Path(state_dir)
        self.failures = 0
        self.first_fail_at: Optional[float] = None
        self.partner_up: Optional[bool] = None
        self.episode_acted = False
        self.revivals = []  # [(ts, planned)]
        self.cap_hold = False
        self.planned_until = 0.0
        self.last_revival: Optional[Dict[str, Any]] = None

    # -- planned signals, mirrored from the Partner's accounting ---------
    def _marker_path(self) -> Path:
        return self.state_dir / PARTNER_MARKER

    def _planned_signal(self, now: float) -> bool:
        if now <= self.planned_until:
            return True
        try:
            data = json.loads(self._marker_path().read_text())
            at = float(data.get("at"))
        except Exception:
            return False
        return 0 <= now - at <= WATCH_PLANNED_WINDOW_S

    def _consume_planned_signal(self) -> None:
        self.planned_until = 0.0
        try:
            self._marker_path().unlink()
        except Exception:
            pass

    def _unplanned_in_window(self, now: float):
        return [t for t, p in self.revivals if not p and now - t < 3600]

    def _planned_in_window(self, now: float):
        return [t for t, p in self.revivals if p and now - t < 3600]

    def note_planned(self, now: float, reason: str = "") -> None:
        self.planned_until = now + WATCH_PLANNED_WINDOW_S
        if self.cap_hold:
            self.cap_hold = False
            self.log("partner watchdog: a planned restart was noted by an operator; the hold lifts")
        else:
            self.log("partner watchdog: planned restart noted (%s); revivals in the next %ds "
                     "count as planned" % (reason or "no reason given", WATCH_PLANNED_WINDOW_S))

    # -- one cycle ---------------------------------------------------------
    def cycle(self, now: float) -> Dict[str, Any]:
        try:
            ok = bool(self.probe())
        except Exception:
            ok = False  # a probe that dies (a wedged Partner holds the port) is a failure
        if ok:
            if self.partner_up is False:
                self.log("partner watchdog: the Partner is answering again")
                # That shutdown ended without our revival (launchd or a human
                # brought it back): its planned marker has served its purpose.
                try:
                    self._marker_path().unlink()
                except Exception:
                    pass
            self.failures = 0
            self.first_fail_at = None
            self.partner_up = True
            self.episode_acted = False
            if self.cap_hold and len(self._unplanned_in_window(now)) < WATCH_MAX_UNPLANNED_PER_HOUR:
                self.cap_hold = False
                self.log("partner watchdog: the hold lifts (the unplanned window has drained)")
            return self.status(now)
        self.failures += 1
        if self.first_fail_at is None:
            self.first_fail_at = now
        self.partner_up = False
        gate = (self.failures >= WATCH_FAIL_THRESHOLD and self.first_fail_at is not None
                and now - self.first_fail_at >= WATCH_FAIL_SPAN_S)
        if gate and not self.episode_acted:
            self.episode_acted = True
            self._act(now)
        return self.status(now)

    def _act(self, now: float) -> None:
        unplanned = len(self._unplanned_in_window(now))
        if unplanned >= WATCH_MAX_UNPLANNED_PER_HOUR:
            self.cap_hold = True
            self.log("partner watchdog: HOLD, %d unplanned Partner deaths in the last hour; "
                     "not restarting it again until the window drains or an operator "
                     "notes a planned restart" % unplanned)
            return
        planned = self._planned_signal(now)
        if planned:
            self._consume_planned_signal()
        self.log("partner watchdog: restarting the Partner (%s)"
                 % ("planned shutdown" if planned else "unplanned death"))
        try:
            ok = bool(self.restart())
        except Exception as exc:  # a broken restart must never kill the watcher
            ok = False
            self.log("partner watchdog: the restart raised: %s" % exc)
        self.revivals.append((now, planned))
        self.last_revival = {"at": _iso(now), "planned": planned,
                             "outcome": "restart issued" if ok else "restart failed"}

    def status(self, now: float) -> Dict[str, Any]:
        return {
            "planned_revivals_last_hour": len(self._planned_in_window(now)),
            "unplanned_revivals_last_hour": len(self._unplanned_in_window(now)),
            "cap_spent": len(self._unplanned_in_window(now)),
            "hold": self.cap_hold,
            "last_revival": self.last_revival,
        }


def _probe_partner() -> bool:
    """Alive means answering at all: a refusal dict still proves the process
    serves its port, while a wedge (alive, port deaf) answers nothing."""
    return status(force=True) is not None


def _restart_partner() -> bool:
    """Restart the Partner's LaunchAgent job. If the job cannot be kicked
    (not loaded), open the bundle instead."""
    import subprocess
    try:
        r = subprocess.run(["launchctl", "kickstart", "-k", "gui/%d/%s" % (os.getuid(), BUNDLE_ID)],
                           capture_output=True, timeout=30)
        if r.returncode == 0:
            return True
        logger.warning("partner watchdog: kickstart answered %s: %s", r.returncode,
                       (r.stderr or b"").decode("utf-8", "ignore")[:200])
    except Exception as exc:
        logger.warning("partner watchdog: kickstart failed: %s", exc)
    try:
        r = subprocess.run(["open", str(Path.home() / "Applications" / "Xod Partner.app")],
                           capture_output=True, timeout=30)
        return r.returncode == 0
    except Exception:
        return False


_watchdog: Optional[PartnerWatchdog] = None


def get_watchdog() -> PartnerWatchdog:
    global _watchdog
    if _watchdog is None:
        _watchdog = PartnerWatchdog(_probe_partner, _restart_partner,
                                    lambda m: logger.info(m), _state_dir())
    return _watchdog


def note_planned_restart(reason: str = "") -> Dict[str, Any]:
    """The operator note: a Partner restart in the next ten minutes is
    planned (a rebuild, an install, a manual restart), so the revival it
    needs does not spend the mirrored cap."""
    wd = get_watchdog()
    wd.note_planned(time.time(), reason)
    return wd.status(time.time())


def start_watchdog() -> None:
    """Start the reciprocal-supervision loop. Only the installed app runs
    it: a dev instance must never fight the production Xod over restarting
    the Partner (the same guard the planned-shutdown marker uses)."""
    from app.services import permissions
    if not permissions.own_bundle_id():
        logger.info("partner watchdog: this process is not the installed app; the watchdog stays off")
        return
    import asyncio

    async def _loop():
        wd = get_watchdog()
        logger.info("partner watchdog: watching the Partner every %ss", WATCH_PROBE_INTERVAL_S)
        while True:
            try:
                await asyncio.to_thread(wd.cycle, time.time())
            except Exception as exc:
                logger.warning("partner watchdog cycle failed: %s", exc)
            await asyncio.sleep(WATCH_PROBE_INTERVAL_S)

    asyncio.create_task(_loop())
