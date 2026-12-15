"""
Repo Worker: the open-source contribution stack as a built-in Xod capability.

Phase 1 (bundle, do not rewrite): the fleet tools stay the fleet tools. This
module wraps their published CLIs behind the harness tool surface
(services/harness.py), shapes every answer as {claimed, verified, evidence},
and encodes the campaign's gate pass (services/repo_worker_policy.py is the
one policy file; the gates come from the maintainer profile's Stages 0 to 6).

  repo_wave, repo_check, repo_friction, repo_racecheck   Greenlight wrappers
  repo_reprocheck, repo_prosecheck, repo_commitcheck     the toolkit gates
  repo_proofcheck                                        Breeze proof receipt check
  repo_ci_gate                                           the full-CI gate
  repo_find_work                                         Stages 0 to 2
  repo_open_plan                                         Stages 3 to 5, dry-run
  repo_watch                                             Stage 6/7, read side

Honesty rules, inherited from the harness: what a CLI said is claimed; what
this module's own checks established is verified; the two are never merged.
A tool that errors, times out, or cannot be read yields verified state
"unknown" with the failure named in evidence, and under the policy an
unknown gate means the candidate does not proceed.
"""
import json
import os
import re
import shutil
import subprocess
import tempfile
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from app.services.repo_worker_policy import POLICY

_CLI = POLICY["cli"]


# ------------------------------------------------------------------ seams
# Module-level so suites can stand in fakes, the way the harness replaces
# its own seams (harness._relay and friends).

def _resolve_argv(argv: List[str]) -> List[str]:
    """npx and npm are .cmd shims on Windows; route them through cmd /c."""
    if os.name == "nt" and argv and argv[0] in ("npx", "npm"):
        return ["cmd", "/c"] + list(argv)
    return list(argv)


def _run_cli(argv: List[str], timeout: Optional[int] = None, cwd: Optional[str] = None,
             input_text: Optional[str] = None) -> Tuple[int, str, str]:
    """Run one CLI. Returns (exit_code, stdout, stderr); a spawn failure or
    a timeout is exit -1 with the reason in stderr, never an exception."""
    try:
        r = subprocess.run(_resolve_argv(argv), capture_output=True, text=True,
                           encoding="utf-8", errors="replace",
                           timeout=timeout or _CLI["cli_timeout_sec"],
                           cwd=cwd, input=input_text,
                           env={**os.environ, "PYTHONDONTWRITEBYTECODE": "1"})
        return r.returncode, r.stdout or "", r.stderr or ""
    except (OSError, subprocess.TimeoutExpired) as e:
        return -1, "", f"{type(e).__name__}: {e}"


def _github_token() -> str:
    """The GitHub access token this Xod signed in with (keychain only,
    services/github_device.py), or "" when there is no sign-in."""
    try:
        from app.services import github_device
        return github_device.stored_token() or ""
    except Exception:
        return ""


def _github_identity() -> Dict[str, Any]:
    """The signed-in GitHub identity, proven by GitHub (github_device.verify)."""
    try:
        from app.services import github_device
        return github_device.verify() or {}
    except Exception:
        return {}


def _http_get_json(url: str, token: str) -> Dict[str, Any]:
    import httpx
    with httpx.Client(timeout=30) as c:
        r = c.get(url, headers={"Authorization": f"Bearer {token}",
                                "Accept": "application/vnd.github+json"})
    r.raise_for_status()
    return r.json()


# ------------------------------------------------------------------ shape

def _shaped(claimed: Any, verified: Any, evidence: List[str],
            data: Any = None) -> Dict[str, Any]:
    out: Dict[str, Any] = {"claimed": claimed, "verified": verified,
                           "evidence": evidence}
    if data is not None:
        out["data"] = data
    return out


def _unknown(tool: str, reason: str, evidence: List[str]) -> Dict[str, Any]:
    return _shaped(None, {"state": "unknown", "tool": tool, "reason": reason},
                   evidence + [f"{tool}: {reason}"])


def _parse_json(text: str) -> Any:
    """Fleet CLIs print one JSON document with --json; be liberal anyway."""
    t = (text or "").strip()
    if not t:
        return None
    try:
        return json.loads(t)
    except ValueError:
        pass
    for i, ch in enumerate(t):
        if ch in "{[":
            try:
                return json.loads(t[i:])
            except ValueError:
                continue
    return None


def _cli_json(tool: str, argv: List[str], ok_exits=(0,), cwd: Optional[str] = None,
              input_text: Optional[str] = None) -> Dict[str, Any]:
    """Run a fleet CLI with --json and shape the answer. A verdict exit
    (racecheck's 1 on RACE) is an ok exit the caller declares."""
    code, out, err = _run_cli(argv, cwd=cwd, input_text=input_text)
    cmdline = " ".join(argv)
    evidence = [f"ran: {cmdline}", f"exit: {code}"]
    if code not in ok_exits:
        tail = (err or out or "").strip()[-300:]
        return _unknown(tool, f"the CLI exited {code}" + (f": {tail}" if tail else ""),
                        evidence)
    data = _parse_json(out)
    if data is None:
        return _unknown(tool, "the CLI answered without parseable JSON",
                        evidence + [f"stdout tail: {out.strip()[-300:]}"])
    return _shaped({"cli": tool, "exit": code}, {"state": "ok", "exit": code},
                   evidence, data=data)


def _need(args: Dict[str, Any], *keys: str) -> None:
    missing = [k for k in keys if not str(args.get(k) or "").strip()]
    if missing:
        raise ValueError(f"missing required arg(s): {', '.join(missing)}")


def _pkg(key: str) -> str:
    return str(_CLI[key])


# ------------------------------------------------------------------ greenlight

def _issue_url(args: Dict[str, Any]) -> str:
    url = str(args.get("issue_url") or "").strip()
    if url:
        return url
    repo = str(args.get("repo") or "").strip()
    issue = str(args.get("issue") or "").strip()
    if repo and issue:
        return f"https://github.com/{repo}/issues/{issue}"
    raise ValueError("missing required arg(s): issue_url, or repo and issue")


def _norm_candidate(c: Dict[str, Any]) -> Dict[str, Any]:
    repo = str(c.get("repo") or c.get("repository") or "").strip()
    url = str(c.get("issue_url") or c.get("url") or "").strip()
    issue: Any = c.get("issue", c.get("issue_number"))
    if (not repo or issue is None) and url:
        m = re.match(r"https://github\.com/([^/]+/[^/]+)/issues/(\d+)", url)
        if m:
            repo = repo or m.group(1)
            issue = issue if issue is not None else int(m.group(2))
    labels = c.get("labels") or []
    if isinstance(labels, list):
        labels = [str(x.get("name") if isinstance(x, dict) else x) for x in labels]
    return {"repo": repo, "issue": issue, "issue_url": url,
            "title": str(c.get("title") or c.get("issue_title") or ""),
            "labels": labels,
            "reasons": c.get("reasons") or c.get("xray") or [],
            "already_open_pr": bool(c.get("already_open_pr") or c.get("own_open_pr")),
            "raw": c}


def greenlight_wave(args: Dict[str, Any]) -> Dict[str, Any]:
    """Stage 0: the build queue from the live Agent Policy Index."""
    argv = ["npx", "-y", _pkg("greenlight"), "wave",
            "--repos", str(int(args.get("repos") or 6)), "--json"]
    if args.get("min_share"):
        argv += ["--min-share", str(int(args["min_share"]))]
    if args.get("stars"):
        argv += ["--stars", str(args["stars"])]
    if args.get("issues_per_repo"):
        argv += ["--issues-per-repo", str(int(args["issues_per_repo"]))]
    res = _cli_json("greenlight wave", argv)
    if res["verified"].get("state") != "ok":
        return res
    data = res["data"]
    raw_list: List[Any] = []
    if isinstance(data, list):
        raw_list = data
    elif isinstance(data, dict):
        for key in ("queue", "candidates", "results", "items", "repos"):
            if isinstance(data.get(key), list):
                raw_list = data[key]
                break
    candidates = [_norm_candidate(c) for c in raw_list if isinstance(c, dict)]
    res["claimed"] = {"queue_size": len(candidates)}
    res["verified"] = {"state": "ok", "candidates": candidates}
    res["evidence"] = res["evidence"] + [
        f"greenlight wave returned {len(candidates)} candidate(s) from the live policy index"]
    return res


_CHECK_VERDICTS = {"GO", "RISKY", "TAKEN", "GATED", "STALE"}


def greenlight_check(args: Dict[str, Any]) -> Dict[str, Any]:
    """Stage 1: Greenlight's verdict on one issue, with its reasons."""
    url = _issue_url(args)
    res = _cli_json("greenlight check",
                    ["npx", "-y", _pkg("greenlight"), "check", url, "--json"])
    if res["verified"].get("state") != "ok":
        return res
    data = res["data"] if isinstance(res["data"], dict) else {}
    verdict = str(data.get("verdict") or data.get("status") or "").upper()
    reasons = data.get("reasons") or data.get("reason") or []
    if verdict not in _CHECK_VERDICTS:
        return _unknown("greenlight check",
                        f"the CLI answered with an unreadable verdict {verdict!r}",
                        res["evidence"])
    res["claimed"] = {"verdict": verdict, "reasons": reasons}
    res["verified"] = {"state": "ok", "verdict": verdict, "reasons": reasons}
    res["evidence"] = res["evidence"] + [f"verdict on {url}: {verdict}"]
    return res


def greenlight_friction(args: Dict[str, Any]) -> Dict[str, Any]:
    """How hard an outside PR is to land in a repo, 0 to 100, with gates."""
    _need(args, "repo")
    argv = ["npx", "-y", _pkg("greenlight"), "friction",
            str(args["repo"]).strip(), "--json"]
    if args.get("lite"):
        argv.append("--lite")
    res = _cli_json("greenlight friction", argv)
    if res["verified"].get("state") != "ok":
        return res
    data = res["data"] if isinstance(res["data"], dict) else {}
    score = data.get("score", data.get("friction"))
    if not isinstance(score, (int, float)):
        return _unknown("greenlight friction", "the CLI answered without a score",
                        res["evidence"])
    res["claimed"] = {"score": score}
    res["verified"] = {"state": "ok", "score": score,
                       "gates": data.get("gates") or data.get("policy_gates") or [],
                       "behavioral_gate": data.get("behavioral_gate")}
    res["evidence"] = res["evidence"] + [f"friction for {args['repo']}: {score}"]
    return res


_RACE_VERDICTS = {"CLEAR", "SUSPECT", "RACE"}


def racecheck(args: Dict[str, Any]) -> Dict[str, Any]:
    """Gate 2's race check: open PRs fixing the same problem, linked or not.
    The CLI exits 1 on RACE; that is a verdict, not a failure."""
    _need(args, "repo", "issue")
    argv = ["npx", "-y", _pkg("greenlight"), "racecheck",
            str(args["repo"]).strip(), str(args["issue"]).strip(), "--json"]
    res = _cli_json("greenlight racecheck", argv, ok_exits=(0, 1))
    if res["verified"].get("state") != "ok":
        return res
    data = res["data"] if isinstance(res["data"], dict) else {}
    verdict = str(data.get("verdict") or data.get("status") or "").upper()
    if verdict not in _RACE_VERDICTS and res["data"] is not None:
        # Some shapes answer with a matches list only; derive conservatively.
        matches = data.get("matches") or data.get("prs") or []
        verdict = "SUSPECT" if matches else "CLEAR"
    if verdict not in _RACE_VERDICTS:
        return _unknown("greenlight racecheck",
                        f"the CLI answered with an unreadable verdict {verdict!r}",
                        res["evidence"])
    matches = data.get("matches") or data.get("prs") or data.get("matched_prs") or []
    res["claimed"] = {"verdict": verdict, "matches": matches}
    res["verified"] = {"state": "ok", "verdict": verdict, "matches": matches}
    res["evidence"] = res["evidence"] + [
        f"racecheck {args['repo']}#{args['issue']}: {verdict}"]
    return res


# ------------------------------------------------------------------ toolkit gates

def reprocheck(args: Dict[str, Any]) -> Dict[str, Any]:
    """The red-green proof: the repro fails on the base, passes on the head."""
    _need(args, "repo_dir", "base", "head")
    argv = ["npx", "-y", _pkg("reprocheck"), "run",
            "--repo", str(args["repo_dir"]), "--base", str(args["base"]),
            "--head", str(args["head"]), "--json"]
    if args.get("cmd"):
        argv += ["--cmd", str(args["cmd"])]
    elif args.get("runner"):
        argv += ["--runner", str(args["runner"])]
    if args.get("test_file"):
        argv += ["--test-file", str(args["test_file"])]
    if args.get("test_name"):
        argv += ["--test-name", str(args["test_name"])]
    res = _cli_json("reprocheck", argv, ok_exits=(0, 1, 3))
    if res["verified"].get("state") != "ok":
        return res
    data = res["data"] if isinstance(res["data"], dict) else {}
    verdict = data.get("verdict") or data.get("status") or data.get("result")
    res["claimed"] = {"verdict": verdict, "receipt": data}
    res["verified"] = {"state": "ok", "verdict": verdict, "receipt": data}
    res["evidence"] = res["evidence"] + [
        f"reprocheck {args['base']}..{args['head']}: {verdict}"]
    return res


_PROSE_KINDS = {"pr-body", "commit", "comment"}


def _prosecheck_argv() -> Optional[List[str]]:
    """Resolve the prosecheck command: the policy file's configured command,
    then the XOD_PROSECHECK_CLI env (a path to a dist/cli.js, or a JSON argv
    list), then the npm package (not yet published; resolves when it is)."""
    configured = _CLI.get("prosecheck_command")
    if configured:
        return [str(x) for x in configured]
    env = os.environ.get("XOD_PROSECHECK_CLI", "").strip()
    if env:
        if env.startswith("["):
            try:
                return [str(x) for x in json.loads(env)]
            except ValueError:
                pass
        return ["node", env]
    return ["npx", "-y", str(_CLI["prosecheck_package"])]


def prosecheck(args: Dict[str, Any]) -> Dict[str, Any]:
    """The prose gate: PR bodies, commit messages, replies. Exit 0 is PASS.
    Exit 1 is a FAIL only when the tool actually ran and answered with a
    verdict document; a run that could not obtain or execute the tool (an
    npx fetch failure against an unpublished package, a missing CLI file)
    also exits 1, and that reads unknown with the tool error named, never
    FAIL. Unknown blocks like a FAIL."""
    kind = str(args.get("kind") or "").strip()
    if kind not in _PROSE_KINDS:
        raise ValueError(f"kind must be one of: {', '.join(sorted(_PROSE_KINDS))}")
    _need(args, "text")
    base_argv = _prosecheck_argv()
    if base_argv is None:
        return _unknown("prosecheck", "no prosecheck command is configured", [])
    argv = base_argv + [kind, "-", "--json"]
    code, out, err = _run_cli(argv, input_text=str(args["text"]))
    evidence = [f"ran: {' '.join(argv)}", f"exit: {code}"]
    if code == 0:
        return _shaped({"verdict": "PASS"}, {"state": "ok", "verdict": "PASS"},
                       evidence + ["prosecheck: PASS"], data=_parse_json(out))
    if code == 1:
        data = _parse_json(out)
        if isinstance(data, dict) and (str(data.get("verdict") or "").upper() == "FAIL"
                                       or data.get("findings")):
            # The tool ran and scored the text: this is a genuine FAIL.
            return _shaped({"verdict": "FAIL", "findings": data},
                           {"state": "ok", "verdict": "FAIL"},
                           evidence + ["prosecheck: FAIL"], data=data)
        # Exit 1 with no verdict document means the tool never ran: npm
        # answering 404 for an unpublished package, node failing to find
        # the CLI, a loader error. An unobtained tool is an unknown gate,
        # and the tool's own error is the named reason.
        tail = (err or out or "").strip()[-300:]
        return _unknown("prosecheck",
                        "prosecheck did not run, so the text was not scored"
                        + (f": {tail}" if tail else ""),
                        evidence)
    tail = (err or out or "").strip()[-300:]
    return _unknown("prosecheck",
                    f"prosecheck could not run (exit {code})" + (f": {tail}" if tail else ""),
                    evidence)


def commitcheck(args: Dict[str, Any]) -> Dict[str, Any]:
    """Commit history hygiene: subjects, sign-off, convention."""
    argv = ["npx", "-y", _pkg("commitcheck"), "check"]
    if args.get("target"):
        argv.append(str(args["target"]))
    argv.append("--json")
    res = _cli_json("commitcheck", argv, ok_exits=(0, 1),
                    cwd=str(args["repo_dir"]) if args.get("repo_dir") else None)
    if res["verified"].get("state") != "ok":
        return res
    data = res["data"]
    res["claimed"] = {"report": data}
    res["verified"] = {"state": "ok", "report": data}
    return res


def proofcheck(args: Dict[str, Any]) -> Dict[str, Any]:
    """Deterministically verify `.code-proof/breeze/` proof receipts (Tier-1
    encoding evidence or confirmed bug refutation). Never runs an LLM."""
    from app.services import proof_evidence
    timeout_sec = int(args.get("timeout_sec") or POLICY["proof_gate"]["timeout_sec"])
    run_lean = bool(args.get("run_lean_check", True))
    skill_dir = args.get("skill_dir")
    if args.get("run_dir"):
        return proof_evidence.verify_breeze_run(
            str(args["run_dir"]),
            source_path=args.get("source_path"),
            skill_dir=skill_dir,
            run_lean_check=run_lean,
            timeout_sec=timeout_sec,
        )
    _need(args, "repo_dir")
    return proof_evidence.verify_repo_proofs(
        str(args["repo_dir"]),
        skill_dir=skill_dir,
        run_lean_check=run_lean,
        timeout_sec=timeout_sec,
    )


# ------------------------------------------------------------------ the full-CI gate

def _detect_commands(repo_dir: str) -> List[str]:
    """The repo's own full checks, when they are discoverable: package.json
    scripts (test, lint, typecheck) or pytest for a Python project."""
    pkg = Path(repo_dir) / "package.json"
    if pkg.exists():
        try:
            scripts = (json.loads(pkg.read_text(encoding="utf-8")) or {}).get("scripts") or {}
        except ValueError:
            scripts = {}
        cmds = [f"npm run {name}" for name in ("test", "lint", "typecheck") if name in scripts]
        if cmds:
            return cmds
    if any((Path(repo_dir) / m).exists()
           for m in ("pyproject.toml", "setup.py", "pytest.ini", "requirements.txt")):
        return ["python -m pytest -q"]
    return []


def _run_commands(commands: List[str], cwd: str, timeout: int) -> Dict[str, Dict[str, Any]]:
    out: Dict[str, Dict[str, Any]] = {}
    env = {**os.environ, "PYTHONDONTWRITEBYTECODE": "1"}
    for cmd in commands:
        try:
            r = subprocess.run(cmd, shell=True, cwd=cwd, capture_output=True,
                               text=True, encoding="utf-8", errors="replace",
                               timeout=timeout, env=env)
            out[cmd] = {"exit": r.returncode,
                        "tail": ((r.stdout or "") + (r.stderr or "")).strip()[-300:]}
        except (OSError, subprocess.TimeoutExpired) as e:
            out[cmd] = {"exit": None, "tail": f"{type(e).__name__}: {e}"}
    return out


def ci_gate(args: Dict[str, Any]) -> Dict[str, Any]:
    """pr_full_ci_gate: the repo's full root checks run on the head and on
    the base, and every failure labelled ours, base red, or unknown from
    the split. Green or base-red-explained passes; ours or unknown does not."""
    _need(args, "repo_dir")
    repo_dir = str(args["repo_dir"])
    base_ref = str(args.get("base_ref") or "origin/main")
    commands = [str(c) for c in args.get("commands") or []] or _detect_commands(repo_dir)
    timeout = int(args.get("timeout_per_command") or 600)
    if not commands:
        return _unknown("repo ci gate",
                        "no check commands given and none could be detected in the repo",
                        [f"repo_dir: {repo_dir}"])
    evidence = [f"base ref: {base_ref}", f"commands: {commands}"]
    ours = _run_commands(commands, repo_dir, timeout)
    tmp = tempfile.mkdtemp(prefix="xod-cigate-base-")
    base_dir = str(Path(tmp) / "base")
    code, _, err = _run_cli(["git", "-C", repo_dir, "worktree", "add", "--detach",
                             base_dir, base_ref])
    if code != 0:
        shutil.rmtree(tmp, ignore_errors=True)
        return _unknown("repo ci gate", f"could not create a base worktree: {err.strip()[-200:]}",
                        evidence)
    try:
        base = _run_commands(commands, base_dir, timeout)
    finally:
        _run_cli(["git", "-C", repo_dir, "worktree", "remove", "--force", base_dir])
        shutil.rmtree(tmp, ignore_errors=True)
    split: Dict[str, str] = {}
    for cmd in commands:
        o, b = ours[cmd]["exit"], base[cmd]["exit"]
        if o is None or b is None:
            split[cmd] = "unknown"
        elif o == 0 and b == 0:
            split[cmd] = "pass"
        elif o != 0 and b != 0:
            split[cmd] = "base_red"
        else:
            split[cmd] = "ours"
    classes = set(split.values())
    if "ours" in classes:
        state = "fail_ours"
    elif "unknown" in classes:
        state = "unknown"
    elif "base_red" in classes:
        state = "base_red_only"
    else:
        state = "pass"
    for cmd in commands:
        evidence.append(
            f"{cmd}: ours exit {ours[cmd]['exit']}, base exit {base[cmd]['exit']} -> {split[cmd]}")
    return _shaped({"ours": ours, "base": base},
                   {"state": state, "split": split}, evidence)


# ------------------------------------------------------------------ policy scan (Gate 3)

_AI_TERMS = re.compile(
    r"\b(a\.?i\.?|llm|agents?|chatgpt|copilot|claude|gpt|ai-generated|"
    r"machine-generated|ai tools?|automated tools?)\b", re.I)
_BAN_TERMS = re.compile(
    r"\b(ban|banned|not allowed|not permitted|do not|don't|never|"
    r"prohibit\w*|forbidden|disallow\w*|reject\w*|no ai\b)", re.I)
_HUMAN_PROSE = re.compile(
    r"(written by a human|human-written|your own words|write (it|them|the .{0,20}) "
    r"yourself|personally writ\w+|own voice)", re.I)
_CONTRIB_CONTEXT = re.compile(
    r"\b(contribut\w+|pull requests?|\bprs?\b|code|issues?|submi\w+|work)\b", re.I)
_PROSE_CONTEXT = re.compile(
    r"\b(description|comment|prose|summar\w+|write|writing|written|text)\b", re.I)
_GFI_TERMS = re.compile(r"good[ -]first[ -]issue|\bgfi\b", re.I)


def _sentences(text: str) -> List[str]:
    parts = re.split(r"[\n\r]+|(?<=[.!?])\s+", text or "")
    return [p.strip() for p in parts if p and p.strip()]


def scan_policy(texts: List[str], labels: Optional[List[str]] = None) -> Dict[str, Any]:
    """Read policy text (a repo's CONTRIBUTING or AGENTS file, or the policy
    evidence inside a Greenlight payload) for the rules Gate 3 enforces:
    label-scoped AI bans, blanket AI bans, and human-written-prose rules.
    Every finding carries the sentence it came from as its evidence."""
    norm_labels = {re.sub(r"[^a-z0-9]+", "-", str(x).lower()).strip("-")
                   for x in (labels or [])}
    bans: List[Dict[str, Any]] = []
    prose_rules: List[Dict[str, Any]] = []
    for text in texts:
        for sent in _sentences(str(text)):
            if not _AI_TERMS.search(sent) or len(sent) > 400:
                continue
            quote = sent.strip()[:300]
            if _HUMAN_PROSE.search(sent):
                prose_rules.append({"scope": "prose", "quote": quote,
                                    "requires_human_prose": True})
                continue
            if not _BAN_TERMS.search(sent):
                continue
            if _GFI_TERMS.search(sent):
                applies = bool(norm_labels & {"good-first-issue", "gfi"})
                bans.append({"scope": "good-first-issue", "quote": quote,
                             "applies": applies})
            elif _PROSE_CONTEXT.search(sent) and not _CONTRIB_CONTEXT.search(sent):
                prose_rules.append({"scope": "prose", "quote": quote,
                                    "requires_human_prose": True})
            elif _CONTRIB_CONTEXT.search(sent):
                bans.append({"scope": "all", "quote": quote, "applies": True})
    return {"bans": bans, "prose_rules": prose_rules}


# ------------------------------------------------------------------ evidence clearing
# A clearing is a person's recorded firsthand proof that a gate's on-paper
# verdict does not hold for this candidate: a maintainer invitation thread
# behind a STALE, a full firsthand read of the AI policy behind a GATED, a
# file-level inspection of every matched PR behind a SUSPECT. It is how
# the hand-run waves clear those verdicts, and find_work and open_plan
# accept the same records so the built-in worker can too. A record names
# its gate, the evidence text, its source, who recorded it, and when.
# Empty or placeholder evidence is not a record: it clears nothing.
# racecheck RACE is never clearable here, exactly as in the hand waves.

_CLEARING_GATES = ("greenlight", "racecheck")
_CLEARING_PLACEHOLDERS = {"", "n/a", "na", "none", "tbd", "todo", "unknown",
                          "placeholder", "cleared", "ok", "yes", "see notes",
                          "see above", "-", "--", "..."}


def _clearing_record(raw: Any) -> Optional[Dict[str, Any]]:
    """One clearing record, normalized, or None when it carries no usable
    evidence (not a dict, an unnamed gate, or empty or placeholder text)."""
    if not isinstance(raw, dict):
        return None
    gate = str(raw.get("gate") or "").strip().lower()
    text = str(raw.get("evidence") or "").strip()
    squashed = re.sub(r"[^a-z0-9 ]+", "", text.lower()).strip()
    if gate not in _CLEARING_GATES:
        return None
    if len(text) < 10 or squashed in _CLEARING_PLACEHOLDERS:
        return None
    return {"gate": gate, "evidence": text,
            "source": str(raw.get("source") or "").strip(),
            "recorded_by": str(raw.get("recorded_by") or "").strip(),
            "recorded_at": str(raw.get("recorded_at") or "").strip()}


def _normalize_clearings(clearings: Optional[List[Dict[str, Any]]],
                         legacy_cleared: bool = False,
                         legacy_evidence: Optional[List[str]] = None
                         ) -> Dict[str, List[Dict[str, Any]]]:
    """All usable clearing records, grouped by gate. The legacy inputs
    (evidence_cleared plus clearing_evidence, the phase 1 shape) become
    records for both gates, so callers written against them keep working."""
    by_gate: Dict[str, List[Dict[str, Any]]] = {g: [] for g in _CLEARING_GATES}
    for raw in clearings or []:
        rec = _clearing_record(raw)
        if rec:
            by_gate[rec["gate"]].append(rec)
    if legacy_cleared:
        for text in legacy_evidence or []:
            for gate in _CLEARING_GATES:
                rec = _clearing_record(
                    {"gate": gate, "evidence": text,
                     "source": "clearing evidence recorded by the caller"})
                if rec:
                    by_gate[gate].append(rec)
    return by_gate


def _clearings_for(clearings: Optional[List[Dict[str, Any]]], repo: str,
                   issue: Any, require_target: bool) -> List[Dict[str, Any]]:
    """The clearing records that belong to one candidate. A record that
    names a repo or an issue must match this candidate; find_work also
    requires the target to be named, since one run gates many candidates."""
    out: List[Dict[str, Any]] = []
    for raw in clearings or []:
        if not isinstance(raw, dict):
            continue
        r = str(raw.get("repo") or "").strip()
        i = raw.get("issue")
        if require_target and (not r or i is None):
            continue
        if r and r.lower() != (repo or "").lower():
            continue
        if i is not None and str(i) != str(issue):
            continue
        out.append(raw)
    return out


def _cleared_evidence(gate: str, verdict: str,
                      records: List[Dict[str, Any]]) -> str:
    parts = []
    for r in records:
        src = r["source"] or "an unnamed source"
        who = r["recorded_by"] or "an unnamed recorder"
        when = r["recorded_at"] or "an unrecorded time"
        parts.append(f"{r['evidence']} (source: {src}; "
                     f"recorded by {who} at {when})")
    return (f"{gate} verdict {verdict} cleared with recorded evidence: "
            + "; ".join(parts))


# ------------------------------------------------------------------ the gate pass

def evaluate_candidate(*, repo: str, labels: Optional[List[str]] = None,
                       check_verdict: Optional[str] = None,
                       race_verdict: Optional[str] = None,
                       policy_texts: Optional[List[str]] = None,
                       already_open_in_repo: bool = False,
                       issue_open: bool = True,
                       issue_assignee: Optional[str] = None,
                       own_login: Optional[str] = None,
                       evidence_cleared: bool = False,
                       clearing_evidence: Optional[List[str]] = None,
                       budget_remaining: Optional[int] = None,
                       for_open: bool = False,
                       policy: Optional[Dict[str, Any]] = None,
                       clearings: Optional[List[Dict[str, Any]]] = None
                       ) -> Dict[str, Any]:
    """The maintainer profile's gate pass, as one pure function. Verdicts
    are pass, kill, or defer; reasons and evidence say which gate decided.
    A gate nobody ran is passed in as None and reads as unknown: a defer,
    never a pass. That is the whole rule. Clearable verdicts (a Greenlight
    RISKY, STALE, or on-paper GATED; a racecheck SUSPECT) pass only with a
    usable clearing record for that gate; the result's "clearings" list
    logs every record with its original verdict and how it landed."""
    policy = policy or POLICY
    gates_policy = policy["gates"]
    reasons: List[str] = []
    evidence: List[str] = []
    gate_states: Dict[str, Dict[str, Any]] = {}
    flags: Dict[str, Any] = {}
    outcome = {"kill": False, "defer": False}
    records = _normalize_clearings(clearings, evidence_cleared, clearing_evidence)
    clearing_applied = {"greenlight": False, "racecheck": False}

    def kill(gate: str, reason: str, ev: Optional[str] = None) -> None:
        outcome["kill"] = True
        gate_states[gate] = {"state": "kill", "detail": reason}
        reasons.append(reason)
        if ev:
            evidence.append(ev)

    def defer(gate: str, reason: str) -> None:
        outcome["defer"] = True
        gate_states[gate] = {"state": "unknown", "detail": reason}
        reasons.append(reason)

    def ok(gate: str, detail: str, ev: Optional[str] = None) -> None:
        gate_states[gate] = {"state": "pass", "detail": detail}
        evidence.append(ev if ev else f"{gate}: {detail}")

    repo_l = (repo or "").lower()
    # Gate 4a: never-build and report-only (the lists are policy data).
    scoped = {k.lower(): v for k, v in (policy.get("never_build_labels") or {}).items()}
    if repo_l in {r.lower() for r in policy.get("report_only") or []}:
        kill("never_build", f"{repo} is report-only (a dedicated effort owns it)")
    elif repo_l in scoped:
        hit = [x for x in (labels or [])
               if re.sub(r"[^a-z0-9]+", "-", str(x).lower()).strip("-")
               in {re.sub(r"[^a-z0-9]+", "-", str(y).lower()).strip("-")
                   for y in scoped[repo_l]}]
        if hit:
            kill("never_build",
                 f"{repo} is never-build on label(s) {hit} (label-scoped standing rule)",
                 f"standing rule scopes {repo} off label(s) {scoped[repo_l]}")
        else:
            ok("never_build", f"{repo} is label-scoped; this candidate's labels do not hit the scope")
    elif repo_l in {r.lower() for r in policy.get("never_build") or []}:
        kill("never_build", f"{repo} is on the never-build list")
    else:
        ok("never_build", f"{repo} is not on the never-build list")

    # Gate 1: Greenlight's verdict on the issue.
    clearable = {v.upper() for v in gates_policy["greenlight_verdicts_clearable"]}
    if check_verdict is None:
        defer("greenlight", "Greenlight's verdict was not read (unknown gate)")
    elif check_verdict.upper() in gates_policy["greenlight_verdicts_pass"]:
        ok("greenlight", f"Greenlight verdict {check_verdict}")
    elif check_verdict.upper() in clearable and records["greenlight"]:
        clearing_applied["greenlight"] = True
        gate_states["greenlight"] = {
            "state": "pass",
            "detail": f"Greenlight verdict {check_verdict}, cleared with "
                      "recorded firsthand evidence",
            "cleared_from": check_verdict.upper()}
        evidence.append(_cleared_evidence("greenlight", check_verdict.upper(),
                                          records["greenlight"]))
    elif check_verdict.upper() == "RISKY":
        defer("greenlight",
              "Greenlight verdict RISKY and not evidence-cleared; a risky candidate defers")
    else:
        kill("greenlight", f"Greenlight verdict {check_verdict}")

    # Gate 2: the fresh racecheck. RACE is never clearable: the branches
    # below consult clearing records only for a clearable verdict, so a
    # record offered against a RACE changes nothing and is logged refused.
    if race_verdict is None:
        defer("racecheck", "racecheck was not run (unknown gate)")
    elif race_verdict.upper() in gates_policy["racecheck_pass"]:
        ok("racecheck", "racecheck CLEAR")
    elif (race_verdict.upper() in gates_policy["racecheck_clearable"]
          and records["racecheck"]):
        clearing_applied["racecheck"] = True
        gate_states["racecheck"] = {
            "state": "pass",
            "detail": f"racecheck {race_verdict}, cleared with recorded "
                      "evidence: every matched PR inspected and proven unrelated",
            "cleared_from": race_verdict.upper()}
        evidence.append(_cleared_evidence("racecheck", race_verdict.upper(),
                                          records["racecheck"]))
    elif race_verdict.upper() == "SUSPECT":
        kill("racecheck", "racecheck SUSPECT and not evidence-cleared")
    else:
        kill("racecheck", f"racecheck {race_verdict}")

    # Gate 3: the repo's own policy, read directly.
    scan = scan_policy(policy_texts or [], labels)
    applied = [b for b in scan["bans"] if b.get("applies")]
    if not policy_texts:
        defer("policy", "the repo's policy text was not read (unknown gate)")
    elif applied:
        for b in applied:
            kill("policy",
                 f"the repo's policy bans this work (scope: {b['scope']})",
                 f"policy quote: {b['quote']}")
    else:
        ok("policy", "no applicable AI scope ban in the policy text read",
           "; ".join(f"scoped but not applicable: {b['quote']}"
                     for b in scan["bans"] if not b.get("applies")) or None)
    if scan["prose_rules"]:
        flags["requires_human_prose"] = True
        evidence.append("policy requires human-written prose: "
                        + scan["prose_rules"][0]["quote"])

    # Gate 4b: one open PR per repo, the issue still open and unassigned.
    if already_open_in_repo and gates_policy["one_open_pr_per_repo"]:
        kill("availability", f"an open PR by this account already exists in {repo}")
    if not issue_open:
        kill("availability", "the issue is no longer open")
    if (issue_assignee and own_login
            and issue_assignee.lower() != own_login.lower()):
        kill("availability", f"the issue is assigned to {issue_assignee}")
    if "availability" not in gate_states:
        ok("availability", "no open PR in the repo; the issue is open and unassigned")

    # Gate 5: budget, only where a push phase is actually proposed.
    if for_open:
        floor = int(gates_policy["min_core_remaining_before_push"])
        if budget_remaining is None:
            defer("budget", "the API budget was not read (unknown gate)")
        elif budget_remaining < floor:
            defer("budget",
                  f"core remaining {budget_remaining} is under the {floor} floor")
        else:
            ok("budget", f"core remaining {budget_remaining} >= {floor}")

    # The clearing log: every usable record, the verdict it was offered
    # against, whether it was applied, and the gate's resulting state. A
    # record against a verdict that needed no clearing, or one that can
    # never clear (a racecheck RACE), is logged with applied False.
    clearing_log: List[Dict[str, Any]] = []
    for gate_name, original in (("greenlight", check_verdict),
                                ("racecheck", race_verdict)):
        for rec in records[gate_name]:
            clearing_log.append({
                "gate": gate_name,
                "original_verdict": str(original).upper() if original else None,
                "evidence": rec["evidence"], "source": rec["source"],
                "recorded_by": rec["recorded_by"],
                "recorded_at": rec["recorded_at"],
                "applied": clearing_applied[gate_name],
                "result": gate_states.get(gate_name, {}).get("state")})

    verdict = "kill" if outcome["kill"] else ("defer" if outcome["defer"] else "pass")
    return {"verdict": verdict, "reasons": reasons, "evidence": evidence,
            "gates": gate_states, "flags": flags, "clearings": clearing_log}


# ------------------------------------------------------------------ find work (Stages 0 to 2)

def _own_open_repos() -> Tuple[set, List[str]]:
    """Repos where the signed-in account already has an open PR, from the
    API directly. No sign-in means an empty set and the gap named."""
    token = _github_token()
    if not token:
        return set(), ["own open PRs not re-read: no GitHub sign-in stored on this Xod; "
                       "the wave queue's own exclusion is the only cover"]
    ident = _github_identity()
    login = str(ident.get("login") or "")
    if not login:
        return set(), ["own open PRs not re-read: the stored GitHub sign-in did not verify"]
    try:
        data = _http_get_json(
            f"https://api.github.com/search/issues?q=author:{login}+type:pr+state:open"
            f"&per_page=100", token)
    except Exception as e:
        return set(), [f"own open PRs not re-read: the search failed ({type(e).__name__})"]
    repos = set()
    for item in data.get("items") or []:
        m = re.match(r"https://api\.github\.com/repos/([^/]+/[^/]+)/", 
                     str(item.get("repository_url") or ""))
        if m:
            repos.add(m.group(1).lower())
    return repos, [f"own open PRs re-read from the API: {len(repos)} repo(s) covered"]


def find_work(args: Dict[str, Any]) -> Dict[str, Any]:
    """Stages 0 to 2: discover from the live index, then gate every
    candidate with fresh tool evidence. Returns only shaped verdicts:
    passed candidates carry their gate evidence; kills and defers carry
    the gate that decided and why. args["clearings"] may carry recorded
    evidence clearings, one record per candidate and gate (repo, issue,
    gate, evidence, source, recorded_by, recorded_at); each candidate's
    entry logs the records that were applied to it."""
    limit = int(args.get("limit") or 8)
    wave = greenlight_wave(args)
    if wave["verified"].get("state") != "ok":
        return _shaped({"stage": "discover"}, wave["verified"],
                        wave["evidence"] + ["find work stopped at discovery"])
    candidates = wave["verified"]["candidates"]
    own_repos, own_evidence = _own_open_repos()
    evidence: List[str] = list(wave["evidence"]) + own_evidence
    passed: List[Dict[str, Any]] = []
    killed: List[Dict[str, Any]] = []
    deferred: List[Dict[str, Any]] = []
    seen_repos = set()
    considered = 0
    for cand in candidates:
        if considered >= limit:
            break
        repo = cand["repo"]
        if not repo or cand["issue"] is None:
            continue
        if repo.lower() in seen_repos:
            continue     # one candidate per repo per run, like the waves
        seen_repos.add(repo.lower())
        considered += 1
        entry: Dict[str, Any] = {"repo": repo, "issue": cand["issue"],
                                 "issue_url": cand["issue_url"],
                                 "title": cand["title"], "labels": cand["labels"]}
        cand_clearings = _clearings_for(args.get("clearings"), repo,
                                         cand["issue"], require_target=True)
        entry["clearings_supplied"] = len(cand_clearings)
        chk = greenlight_check({"issue_url": cand["issue_url"]})
        check_verdict = (chk["verified"].get("verdict")
                         if chk["verified"].get("state") == "ok" else None)
        entry["check"] = chk["claimed"] or chk["verified"]
        evidence += chk["evidence"]
        race_verdict = None
        # A GATED or STALE check normally ends the candidate here, so the
        # race gate is honestly recorded as not run. A usable greenlight
        # clearing record reopens the candidate, and then the race gate
        # runs fresh like any other candidate's.
        gl_cleared = any(rec and rec["gate"] == "greenlight"
                         for rec in (_clearing_record(r) for r in cand_clearings))
        if check_verdict not in ("GATED", "STALE") or gl_cleared:
            race = racecheck({"repo": repo, "issue": cand["issue"]})
            race_verdict = (race["verified"].get("verdict")
                            if race["verified"].get("state") == "ok" else None)
            entry["racecheck"] = race["claimed"] or race["verified"]
            evidence += race["evidence"]
        fric = greenlight_friction({"repo": repo, "lite": True})
        entry["friction"] = fric["verified"] if fric["verified"].get("state") == "ok" \
            else fric["verified"]
        evidence += fric["evidence"]
        policy_texts = [json.dumps(chk.get("data") or {}),
                        json.dumps(fric.get("data") or {}),
                        " ".join(str(r) for r in cand["reasons"])]
        gate = evaluate_candidate(
            repo=repo, labels=cand["labels"], check_verdict=check_verdict,
            race_verdict=race_verdict, policy_texts=policy_texts,
            already_open_in_repo=(repo.lower() in own_repos
                                  or bool(cand["already_open_pr"])),
            clearings=cand_clearings)
        entry["gate"] = gate
        entry["clearings"] = gate.get("clearings") or []
        evidence += [f"{repo}#{cand['issue']}: {e}" for e in gate["evidence"]]
        {"pass": passed, "kill": killed, "defer": deferred}[gate["verdict"]].append(entry)
    verified = {"state": "ok", "considered": considered,
                "passed": passed, "killed": killed, "deferred": deferred,
                "counts": {"passed": len(passed), "killed": len(killed),
                           "deferred": len(deferred)}}
    return _shaped({"stage": "find_work", "wave_queue": len(candidates)},
                   verified, evidence)


# ------------------------------------------------------------------ open plan (Stages 3 to 5, dry-run)

def open_plan(args: Dict[str, Any]) -> Dict[str, Any]:
    """Stages 3 to 5 behind the approval model, exercised in dry-run only:
    re-run the gates fresh, run the prose, commit, and CI gates against the
    prepared work when it is provided, and return the plan with its
    evidence. Phase 1 policy (repo_worker_policy.open.allow_real_open) is
    False, so this never pushes and never opens, whatever the gates say."""
    _need(args, "repo", "issue")
    repo, issue = str(args["repo"]), args["issue"]
    url = _issue_url(args)
    chk = greenlight_check({"issue_url": url})
    check_verdict = (chk["verified"].get("verdict")
                     if chk["verified"].get("state") == "ok" else None)
    race = racecheck({"repo": repo, "issue": issue})
    race_verdict = (race["verified"].get("verdict")
                    if race["verified"].get("state") == "ok" else None)
    plan_clearings = _clearings_for(args.get("clearings"), repo, issue,
                                    require_target=False)
    gate = evaluate_candidate(
        repo=repo, labels=args.get("labels") or [], check_verdict=check_verdict,
        race_verdict=race_verdict,
        policy_texts=[json.dumps(chk.get("data") or {})],
        already_open_in_repo=bool(args.get("already_open_in_repo")),
        budget_remaining=args.get("budget_remaining"), for_open=True,
        clearings=plan_clearings)
    evidence: List[str] = chk["evidence"] + race["evidence"] + gate["evidence"]
    blocked_by = [r for r in gate["reasons"]]
    gate_results: Dict[str, Any] = {"candidate": gate}

    if args.get("pr_body"):
        prose = prosecheck({"kind": "pr-body", "text": args["pr_body"]})
        gate_results["prose"] = prose["verified"]
        evidence += prose["evidence"]
        if prose["verified"].get("verdict") != "PASS":
            blocked_by.append("prosecheck did not PASS the draft PR body")
    else:
        gate_results["prose"] = {"state": "not_run",
                                 "reason": "no draft PR body was provided"}
        blocked_by.append("no draft PR body provided for the prose gate")

    if args.get("commit_messages"):
        fails = []
        for i, msg in enumerate(args["commit_messages"]):
            prose = prosecheck({"kind": "commit", "text": msg})
            evidence += prose["evidence"]
            if prose["verified"].get("verdict") != "PASS":
                fails.append(i)
        gate_results["commit_prose"] = {"state": "ok", "failed_indexes": fails}
        if fails:
            blocked_by.append(f"prosecheck did not PASS commit message(s) {fails}")

    if args.get("clone_dir"):
        cc = commitcheck({"repo_dir": args["clone_dir"],
                          "target": args.get("commit_target")})
        gate_results["commitcheck"] = cc["verified"]
        evidence += cc["evidence"]
        cig = ci_gate({"repo_dir": args["clone_dir"],
                       "base_ref": args.get("base_ref") or "origin/main",
                       "commands": args.get("commands") or []})
        gate_results["ci_gate"] = cig["verified"]
        evidence += cig["evidence"]
        if cig["verified"].get("state") not in ("pass", "base_red_only"):
            blocked_by.append(
                f"the full CI gate reads {cig['verified'].get('state')}, not pass")

    proof_receipt: Optional[Dict[str, Any]] = None
    proof_run_dir = args.get("proof_run_dir")
    clone_dir = args.get("clone_dir")
    should_check_proof = bool(
        proof_run_dir
        or args.get("proof_check")
        or (clone_dir and (Path(str(clone_dir)) / ".code-proof" / "breeze").is_dir())
    )
    if should_check_proof and (proof_run_dir or clone_dir):
        p_args: Dict[str, Any] = {
            "run_lean_check": bool(args.get("run_lean_check", True)),
        }
        if proof_run_dir:
            p_args["run_dir"] = proof_run_dir
            if args.get("proof_source_path"):
                p_args["source_path"] = args["proof_source_path"]
        else:
            p_args["repo_dir"] = clone_dir
        if args.get("proof_skill_dir"):
            p_args["skill_dir"] = args["proof_skill_dir"]
        pr = proofcheck(p_args)
        gate_results["proof"] = {
            "tier": pr.get("tier"),
            "limits": pr.get("limits") or [],
            **pr["verified"],
        }
        evidence += pr["evidence"]
        if (POLICY["proof_gate"]["block_on_confirmed_bug"]
                and pr["verified"].get("blocks_approval")):
            blocked_by.append(
                "code-proof Breeze confirmed a bug via Lean refutation + native replay")
        if pr.get("tier") in ("tier_1_breeze_encoding", "refuted_bug_confirmed"):
            proof_receipt = gate_results["proof"]

    would_open = gate["verdict"] == "pass" and not blocked_by
    steps = [
        "fresh clone of the repo, smallest fix in the repo's own style",
        "repo tests run; new tests red on unfixed code when practical",
        "reprocheck: the repro fails on the base and passes with the fix",
        "prosecheck on the PR body and every commit message; commitcheck on the history",
        "the full CI gate: the repo's root checks, ours vs base split",
        "push the branch (never force), open the PR, verify it by read-back",
    ]
    evidence.append(
        "phase 1 policy: repo_worker_policy.open.allow_real_open is False; "
        "this plan is a dry run. Nothing was pushed and no PR was opened.")
    verified = {"state": "dry_run", "would_open": would_open,
                "blocked_by": blocked_by, "gates": gate_results,
                "clearings": gate.get("clearings") or [],
                "proof_receipt": proof_receipt,
                "requires_approval": bool(POLICY["open"]["requires_approval"]),
                "requires_human_prose": bool(gate["flags"].get("requires_human_prose"))}
    return _shaped({"plan_for": f"{repo}#{issue}", "steps": steps}, verified, evidence)


# ------------------------------------------------------------------ watch (Stages 6 and 7, read side)

def _attention(pr: Dict[str, Any]) -> str:
    if pr.get("changes_requested") or pr.get("stale_label"):
        return "needs_attention"
    if pr.get("checks") in ("failure", "error") or pr.get("mergeable") is False:
        return "needs_attention"
    if pr.get("checks") in ("success",) and not pr.get("changes_requested"):
        return "waiting_on_maintainer"
    return "quiet"


def watch(args: Dict[str, Any]) -> Dict[str, Any]:
    """Stage 6's read side: the signed-in account's open PRs with their
    attention state (reviews, checks, conflicts, stale marks), prwatch
    style. Read-only. No sign-in on this Xod reads as an honest unknown."""
    token = _github_token()
    if not token:
        return _unknown("repo watch",
                        "no GitHub sign-in is stored on this Xod, so there is "
                        "no account whose open PRs could be read", [])
    ident = _github_identity()
    login = str(ident.get("login") or "")
    if not login:
        return _unknown("repo watch",
                        "the stored GitHub sign-in did not verify against GitHub", [])
    limit = min(int(args.get("limit") or 25), 50)
    try:
        data = _http_get_json(
            f"https://api.github.com/search/issues?q=author:{login}+type:pr+state:open"
            f"&per_page={limit}", token)
    except Exception as e:
        return _unknown("repo watch", f"the open-PR search failed ({type(e).__name__})", [])
    evidence = [f"identity verified as {login}",
                f"open PRs found: {len(data.get('items') or [])}"]
    prs: List[Dict[str, Any]] = []
    for item in (data.get("items") or [])[:limit]:
        m = re.match(r"https://api\.github\.com/repos/([^/]+/[^/]+)/",
                     str(item.get("repository_url") or ""))
        repo = m.group(1) if m else ""
        number = item.get("number")
        entry: Dict[str, Any] = {
            "repo": repo, "number": number, "title": item.get("title"),
            "url": item.get("html_url"),
            "labels": [str(x.get("name")) for x in item.get("labels") or []],
            "updated_at": item.get("updated_at")}
        entry["stale_label"] = any("stale" in x.lower() for x in entry["labels"])
        try:
            pr = _http_get_json(
                f"https://api.github.com/repos/{repo}/pulls/{number}", token)
            entry["mergeable"] = pr.get("mergeable")
            head = ((pr.get("head") or {}).get("sha")) or ""
            status = _http_get_json(
                f"https://api.github.com/repos/{repo}/commits/{head}/status", token)
            entry["checks"] = status.get("state")
            reviews = _http_get_json(
                f"https://api.github.com/repos/{repo}/pulls/{number}/reviews"
                f"?per_page=100", token)
            latest: Dict[str, str] = {}
            for r in reviews if isinstance(reviews, list) else []:
                who = str((r.get("user") or {}).get("login") or "")
                if who and r.get("state") in ("APPROVED", "CHANGES_REQUESTED"):
                    latest[who] = str(r["state"])
            entry["changes_requested"] = "CHANGES_REQUESTED" in latest.values()
            entry["approved"] = "APPROVED" in latest.values()
        except Exception as e:
            entry["detail_error"] = f"{type(e).__name__}"
            evidence.append(f"{repo}#{number}: detail read failed ({type(e).__name__})")
        entry["attention"] = _attention(entry)
        prs.append(entry)
    verified = {"state": "ok", "login": login,
                "needs_attention": [p for p in prs if p["attention"] == "needs_attention"],
                "waiting_on_maintainer": [p for p in prs
                                          if p["attention"] == "waiting_on_maintainer"],
                "quiet": [p for p in prs if p["attention"] == "quiet"]}
    return _shaped({"open_prs": len(prs)}, verified, evidence)


# ------------------------------------------------------------------ dispatch

TOOLS = {
    "repo_wave": greenlight_wave,
    "repo_check": greenlight_check,
    "repo_friction": greenlight_friction,
    "repo_racecheck": racecheck,
    "repo_reprocheck": reprocheck,
    "repo_prosecheck": prosecheck,
    "repo_commitcheck": commitcheck,
    "repo_proofcheck": proofcheck,
    "repo_ci_gate": ci_gate,
    "repo_find_work": find_work,
    "repo_open_plan": open_plan,
    "repo_watch": watch,
}


def run_tool(name: str, args: Dict[str, Any]) -> Dict[str, Any]:
    """One Repo Worker tool by its surface name. Raises ValueError for a
    bad request shape; tool failures come back as shaped unknowns."""
    fn = TOOLS.get(name)
    if fn is None:
        raise ValueError(f"unknown repo worker tool {name!r}")
    return fn(args or {})
