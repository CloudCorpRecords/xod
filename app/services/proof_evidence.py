"""Deterministic verification and normalization of `.code-proof/` proof receipts.

Xod's honesty rule applies strictly here:
  - What an agent wrote in REPORT.md is *claimed*.
  - What this module checks directly (source SHA-256 freshness, frozen spec
    hash, LEDGER.md approximation classes, and `breeze_check.py` Lean 4 kernel
    audit) is *verified*.
  - A Breeze `_ok` pass is NEVER presented as "code is verified" or "safe":
    it is classified as `tier_1_breeze_encoding` and always carries its
    explicit encoding and ledger limits.
  - A Breeze refutation (`*_not_ok`) backed by a confirmed native replay is
    classified as `refuted_bug_confirmed` and sets `blocks_approval = True`.
"""
from __future__ import annotations

import hashlib
import os
import re
import subprocess
import sys
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

TIER_0_TESTS = "tier_0_tests"
TIER_1_BREEZE_ENCODING = "tier_1_breeze_encoding"
TIER_2_FLIGHT_SEMANTICS = "tier_2_flight_semantics"
TIER_3_CERT_CSEM = "tier_3_cert_csem"
TIER_REFUTED_BUG = "refuted_bug_confirmed"
TIER_UNKNOWN = "unknown"

BREEZE_TRUST_BOUNDARY_NOTE = (
    "Breeze theorem covers only the hand-authored Lean encoding and spec under "
    "the stated preconditions; equivalence to the source AST is not proved in Lean."
)

# Test seam: (argv, timeout_sec, cwd, env) -> (returncode, stdout, stderr)
_run_cmd_fn: Optional[
    Callable[[List[str], int, Optional[str], Optional[Dict[str, str]]], Tuple[int, str, str]]
] = None


def _run_cmd(
    argv: List[str],
    timeout_sec: int = 180,
    cwd: Optional[str] = None,
    env: Optional[Dict[str, str]] = None,
) -> Tuple[int, str, str]:
    if _run_cmd_fn is not None:
        return _run_cmd_fn(argv, timeout_sec, cwd, env)
    merged_env = dict(os.environ)
    elan_bin = str(Path.home() / ".elan" / "bin")
    if Path(elan_bin).is_dir() and elan_bin not in merged_env.get("PATH", ""):
        merged_env["PATH"] = f"{elan_bin}{os.pathsep}{merged_env.get('PATH', '')}"
    if env:
        merged_env.update(env)
    try:
        proc = subprocess.run(
            argv,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout_sec,
            cwd=cwd,
            env=merged_env,
        )
        return proc.returncode, proc.stdout or "", proc.stderr or ""
    except (OSError, subprocess.TimeoutExpired) as exc:
        return -1, "", f"{type(exc).__name__}: {exc}"


def find_code_proof_skill(explicit: Optional[str] = None) -> Optional[Path]:
    """Locate an installed `code-proof` skill directory containing Breeze checkers."""
    candidates: List[Path] = []
    if explicit:
        candidates.append(Path(explicit))
    env_dir = os.environ.get("XOD_CODE_PROOF_SKILL", "").strip()
    if env_dir:
        candidates.append(Path(env_dir))
    candidates.extend([
        Path.home() / ".agents" / "skills" / "code-proof",
        Path.home() / ".claude" / "skills" / "code-proof",
    ])
    for cand in candidates:
        breeze_bin = cand / "breeze" / "bin"
        if (breeze_bin / "breeze_check.py").is_file() and (breeze_bin / "breeze-freeze").is_file():
            return cand
    return None


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def parse_input_md(path: Path) -> Dict[str, Any]:
    """Parse `INPUT.md` for original source path, recorded sha256, entry function, and semantics."""
    out: Dict[str, Any] = {
        "source_path": None,
        "source_sha256": None,
        "entry_function": None,
        "semantics": None,
    }
    if not path.is_file():
        return out
    text = path.read_text(encoding="utf-8", errors="replace")

    m_sha = re.search(r"(?:sha-?256)\s*\**\s*[:=]\s*`?([0-9a-fA-F]{64})`?", text, re.I)
    if m_sha:
        out["source_sha256"] = m_sha.group(1).lower()

    m_src = re.search(r"(?:source\s*path|original\s*path|file)\s*\**\s*[:=]\s*`?([^\n`]+)`?", text, re.I)
    if m_src:
        out["source_path"] = m_src.group(1).strip()

    m_entry = re.search(r"(?:entry\s*function|function)\s*\**\s*[:=]\s*`?([^\n`]+)`?", text, re.I)
    if m_entry:
        out["entry_function"] = m_entry.group(1).strip()

    m_sem = re.search(r"(?:semantics)\s*\**\s*[:=]\s*`?([^\n`]+)`?", text, re.I)
    if m_sem:
        out["semantics"] = m_sem.group(1).strip()

    return out


def parse_ledger_md(path: Path) -> Dict[str, Any]:
    """Parse `LEDGER.md` for frozen hash, approximation class counts, and non-exact limits."""
    out: Dict[str, Any] = {
        "frozen_hash": None,
        "approx_counts": {"exact": 0, "over": 0, "under": 0, "divergent": 0},
        "limits": [],
    }
    if not path.is_file():
        return out
    text = path.read_text(encoding="utf-8", errors="replace")

    # Last `frozen: <64-hex>` line wins per BREEZE.md.
    frozen_matches = re.findall(r"^\s*frozen:\s*([0-9a-fA-F]{64})\b", text, re.M)
    if frozen_matches:
        out["frozen_hash"] = frozen_matches[-1].lower()

    for line in text.splitlines():
        stripped = line.strip()
        if not stripped.startswith("|") or stripped.startswith("|---"):
            continue
        cells = [c.strip() for c in stripped.strip("|").split("|")]
        if len(cells) < 2:
            continue
        cls_raw = cells[1].strip("` ").lower()
        if cls_raw in out["approx_counts"]:
            out["approx_counts"][cls_raw] += 1
            if cls_raw in ("under", "divergent"):
                construct = cells[0].strip("` ")
                detail = cells[2].strip() if len(cells) >= 3 else ""
                note = f"{cls_raw}: {construct}" + (f" ({detail})" if detail else "")
                out["limits"].append(note[:240])
    return out


def parse_report_md(path: Path) -> Dict[str, Any]:
    """Extract claimed outcome, difftest summary, and replay status from `REPORT.md`."""
    out: Dict[str, Any] = {
        "headline": None,
        "claimed_outcome": None,
        "bug_confirmed_claimed": False,
        "difftest_agreed": None,
        "difftest_disagreed": None,
    }
    if not path.is_file():
        return out
    text = path.read_text(encoding="utf-8", errors="replace")
    for line in text.splitlines():
        if line.strip().startswith("# "):
            out["headline"] = line.strip()[2:].strip()
            break
    if out["headline"]:
        m_out = re.search(r"breeze lane:\s*(.+)$", out["headline"], re.I)
        if m_out:
            out["claimed_outcome"] = m_out.group(1).strip()
            if "bug confirmed" in out["claimed_outcome"].lower():
                out["bug_confirmed_claimed"] = True
    m_diff = re.search(r"agreed\s*=\s*(\d+).*?disagreed\s*=\s*(\d+)", text, re.I)
    if m_diff:
        out["difftest_agreed"] = int(m_diff.group(1))
        out["difftest_disagreed"] = int(m_diff.group(2))
    return out


def _find_verify_pair(run_dir: Path) -> Tuple[Optional[Path], Optional[Path], str]:
    """Find (Verify*.lean, LEDGER*.md, semantics_key) inside a Breeze run directory."""
    candidates = [
        ("Verify.lean", "LEDGER.md", "wp"),
        ("Verify_wp.lean", "LEDGER_wp.md", "wp"),
        ("Verify_sc.lean", "LEDGER_sc.md", "sc"),
    ]
    for v_name, l_name, sem in candidates:
        v_path = run_dir / v_name
        l_path = run_dir / l_name
        if v_path.is_file():
            return v_path, (l_path if l_path.is_file() else None), sem
    return None, None, "wp"


def verify_breeze_run(
    run_dir: str | Path,
    *,
    source_path: Optional[str | Path] = None,
    skill_dir: Optional[str] = None,
    run_lean_check: bool = True,
    timeout_sec: int = 180,
) -> Dict[str, Any]:
    """Deterministically verify one `.code-proof/breeze/<name>/` run folder.

    Returns Xod's standard `{claimed, verified, evidence, tier, limits, data}` shape.
    """
    rdir = Path(run_dir)
    evidence: List[str] = [f"run_dir: {rdir}"]
    limits: List[str] = [BREEZE_TRUST_BOUNDARY_NOTE]

    if not rdir.is_dir():
        return {
            "claimed": None,
            "verified": {"state": "unknown", "reason": "Breeze run directory does not exist",
                         "blocks_approval": False},
            "evidence": evidence,
            "tier": TIER_UNKNOWN,
            "limits": limits,
            "data": {},
        }

    verify_lean, ledger_md, sem_key = _find_verify_pair(rdir)
    input_info = parse_input_md(rdir / "INPUT.md")
    ledger_info = parse_ledger_md(ledger_md) if ledger_md else {
        "frozen_hash": None,
        "approx_counts": {"exact": 0, "over": 0, "under": 0, "divergent": 0},
        "limits": [],
    }
    report_info = parse_report_md(rdir / "REPORT.md")
    limits.extend(ledger_info["limits"])

    claimed = {
        "lane": "breeze",
        "semantics": sem_key,
        "entry_function": input_info.get("entry_function"),
        "headline": report_info.get("headline"),
        "outcome": report_info.get("claimed_outcome"),
        "difftest_agreed": report_info.get("difftest_agreed"),
        "difftest_disagreed": report_info.get("difftest_disagreed"),
    }

    if verify_lean is None:
        return {
            "claimed": claimed,
            "verified": {"state": "unknown", "reason": "Verify.lean not found in run directory",
                         "blocks_approval": False},
            "evidence": evidence,
            "tier": TIER_UNKNOWN,
            "limits": limits,
            "data": {"input": input_info, "ledger": ledger_info, "report": report_info},
        }

    # 1. Source SHA-256 freshness check
    resolved_src: Optional[Path] = None
    if source_path is not None:
        resolved_src = Path(source_path)
    elif input_info.get("source_path"):
        cand_src = Path(input_info["source_path"])
        if cand_src.is_file():
            resolved_src = cand_src

    source_fresh: Optional[bool] = None
    actual_src_sha: Optional[str] = None
    if resolved_src is not None and resolved_src.is_file():
        actual_src_sha = _sha256_file(resolved_src)
        recorded_sha = input_info.get("source_sha256")
        if recorded_sha:
            source_fresh = (actual_src_sha == recorded_sha)
            evidence.append(
                f"source sha256 ({resolved_src.name}): "
                + ("match" if source_fresh else f"MISMATCH (recorded {recorded_sha[:12]} != actual {actual_src_sha[:12]})")
            )
            if not source_fresh:
                return {
                    "claimed": claimed,
                    "verified": {
                        "state": "unknown",
                        "reason": "stale proof: source file SHA-256 does not match INPUT.md",
                        "source_fresh": False,
                        "blocks_approval": False,
                    },
                    "evidence": evidence,
                    "tier": TIER_UNKNOWN,
                    "limits": limits,
                    "data": {
                        "input": input_info,
                        "ledger": ledger_info,
                        "report": report_info,
                        "actual_source_sha256": actual_src_sha,
                    },
                }
        else:
            evidence.append(f"source sha256 ({resolved_src.name}): not recorded in INPUT.md")
    elif source_path is not None:
        evidence.append(f"source path missing: {source_path}")
        return {
            "claimed": claimed,
            "verified": {
                "state": "unknown",
                "reason": f"target source file not found: {source_path}",
                "source_fresh": False,
                "blocks_approval": False,
            },
            "evidence": evidence,
            "tier": TIER_UNKNOWN,
            "limits": limits,
            "data": {"input": input_info, "ledger": ledger_info, "report": report_info},
        }

    # 2. Locate installed code-proof skill
    skill = find_code_proof_skill(skill_dir)
    if skill is None:
        evidence.append("code-proof skill not installed (breeze_check.py unavailable)")
        return {
            "claimed": claimed,
            "verified": {
                "state": "unknown",
                "reason": "code-proof skill not installed; Lean kernel check not run",
                "source_fresh": source_fresh,
                "blocks_approval": False,
            },
            "evidence": evidence,
            "tier": TIER_UNKNOWN,
            "limits": limits,
            "data": {"input": input_info, "ledger": ledger_info, "report": report_info},
        }

    breeze_freeze = skill / "breeze" / "bin" / "breeze-freeze"
    breeze_check = skill / "breeze" / "bin" / "breeze_check.py"

    # 3. Verify frozen hash
    frozen_matched: Optional[bool] = None
    computed_freeze_hash: Optional[str] = None
    if ledger_info.get("frozen_hash"):
        rc_f, out_f, err_f = _run_cmd([str(breeze_freeze), str(verify_lean)], timeout_sec=30)
        if rc_f == 0 and out_f.strip():
            computed_freeze_hash = out_f.strip().splitlines()[-1].strip().lower()
            frozen_matched = (computed_freeze_hash == ledger_info["frozen_hash"])
            evidence.append(
                f"frozen hash: {'match' if frozen_matched else 'MISMATCH'} ({computed_freeze_hash[:12]})"
            )
            if not frozen_matched:
                return {
                    "claimed": claimed,
                    "verified": {
                        "state": "unknown",
                        "reason": "frozen spec hash in LEDGER.md does not match Verify.lean",
                        "source_fresh": source_fresh,
                        "frozen_matched": False,
                        "blocks_approval": False,
                    },
                    "evidence": evidence,
                    "tier": TIER_UNKNOWN,
                    "limits": limits,
                    "data": {
                        "input": input_info,
                        "ledger": ledger_info,
                        "report": report_info,
                        "computed_freeze_hash": computed_freeze_hash,
                    },
                }
        else:
            evidence.append(f"breeze-freeze failed (exit {rc_f}): {(err_f or out_f).strip()[:160]}")
    else:
        evidence.append("no frozen hash recorded in LEDGER.md")

    if not run_lean_check:
        return {
            "claimed": claimed,
            "verified": {
                "state": "unknown",
                "reason": "Lean kernel check skipped by caller (run_lean_check=False)",
                "source_fresh": source_fresh,
                "frozen_matched": frozen_matched,
                "blocks_approval": False,
            },
            "evidence": evidence,
            "tier": TIER_UNKNOWN,
            "limits": limits,
            "data": {"input": input_info, "ledger": ledger_info, "report": report_info},
        }

    # 4. Run official breeze_check.py (compiles + audits axioms, sorry, frozen hash, WfProgram)
    rc_c, out_c, err_c = _run_cmd([sys.executable, str(breeze_check), str(verify_lean)], timeout_sec=timeout_sec)
    first_line = (out_c.strip().splitlines() or [""])[0].strip()
    evidence.append(f"breeze_check.py exit={rc_c}: {first_line or (err_c.strip()[:160])}")

    m_pass = re.match(r"^(?:breeze-check:\s*)?PASS\s+(\S+)", first_line)
    if rc_c != 0 or not m_pass:
        return {
            "claimed": claimed,
            "verified": {
                "state": "unknown",
                "reason": f"breeze_check.py did not PASS: {first_line or err_c.strip()[:160]}",
                "source_fresh": source_fresh,
                "frozen_matched": frozen_matched,
                "blocks_approval": False,
            },
            "evidence": evidence,
            "tier": TIER_UNKNOWN,
            "limits": limits,
            "data": {"input": input_info, "ledger": ledger_info, "report": report_info},
        }

    theorem = m_pass.group(1)
    is_refutation = theorem.endswith("_not_ok")

    if is_refutation:
        confirmed = bool(report_info.get("bug_confirmed_claimed"))
        tier = TIER_REFUTED_BUG if confirmed else TIER_UNKNOWN
        state = "bug_confirmed" if confirmed else "bug_suspected"
        return {
            "claimed": claimed,
            "verified": {
                "state": state,
                "lane": "breeze",
                "semantics": sem_key,
                "theorem": theorem,
                "frozen_hash": computed_freeze_hash or ledger_info.get("frozen_hash"),
                "source_sha256": actual_src_sha or input_info.get("source_sha256"),
                "source_fresh": source_fresh,
                "frozen_matched": frozen_matched,
                "approx_counts": ledger_info["approx_counts"],
                "blocks_approval": confirmed,
            },
            "evidence": evidence,
            "tier": tier,
            "limits": limits,
            "data": {"input": input_info, "ledger": ledger_info, "report": report_info},
        }

    return {
        "claimed": claimed,
        "verified": {
            "state": "pass",
            "lane": "breeze",
            "semantics": sem_key,
            "theorem": theorem,
            "frozen_hash": computed_freeze_hash or ledger_info.get("frozen_hash"),
            "source_sha256": actual_src_sha or input_info.get("source_sha256"),
            "source_fresh": source_fresh,
            "frozen_matched": frozen_matched,
            "approx_counts": ledger_info["approx_counts"],
            "blocks_approval": False,
        },
        "evidence": evidence,
        "tier": TIER_1_BREEZE_ENCODING,
        "limits": limits,
        "data": {"input": input_info, "ledger": ledger_info, "report": report_info},
    }


def verify_repo_proofs(
    repo_dir: str | Path,
    *,
    skill_dir: Optional[str] = None,
    run_lean_check: bool = True,
    timeout_sec: int = 180,
) -> Dict[str, Any]:
    """Verify all `.code-proof/breeze/*/` runs under `repo_dir`."""
    breeze_root = Path(repo_dir) / ".code-proof" / "breeze"
    if not breeze_root.is_dir():
        return {
            "claimed": {"runs": 0},
            "verified": {"state": "not_present", "runs": 0, "blocks_approval": False},
            "evidence": [f"no .code-proof/breeze directory under {repo_dir}"],
            "tier": TIER_0_TESTS,
            "limits": [],
            "data": {"runs": []},
        }

    run_dirs = sorted(p for p in breeze_root.iterdir() if p.is_dir())
    if not run_dirs:
        return {
            "claimed": {"runs": 0},
            "verified": {"state": "not_present", "runs": 0, "blocks_approval": False},
            "evidence": [f"empty .code-proof/breeze directory under {repo_dir}"],
            "tier": TIER_0_TESTS,
            "limits": [],
            "data": {"runs": []},
        }

    results: List[Dict[str, Any]] = []
    evidence: List[str] = []
    limits: List[str] = []
    confirmed_bugs: List[str] = []
    passed_theorems: List[str] = []

    for rdir in run_dirs:
        res = verify_breeze_run(
            rdir,
            skill_dir=skill_dir,
            run_lean_check=run_lean_check,
            timeout_sec=timeout_sec,
        )
        results.append({"name": rdir.name, **res})
        evidence.extend(res["evidence"])
        for lim in res["limits"]:
            if lim not in limits:
                limits.append(lim)
        v = res["verified"]
        if res["tier"] == TIER_REFUTED_BUG:
            confirmed_bugs.append(f"{rdir.name} ({v.get('theorem')})")
        elif res["tier"] == TIER_1_BREEZE_ENCODING:
            passed_theorems.append(f"{rdir.name}:{v.get('theorem')}")

    if confirmed_bugs:
        return {
            "claimed": {"runs": len(run_dirs)},
            "verified": {
                "state": "bug_confirmed",
                "runs": len(run_dirs),
                "confirmed_bugs": confirmed_bugs,
                "passed_theorems": passed_theorems,
                "blocks_approval": True,
            },
            "evidence": evidence,
            "tier": TIER_REFUTED_BUG,
            "limits": limits,
            "data": {"runs": results},
        }

    if passed_theorems:
        return {
            "claimed": {"runs": len(run_dirs)},
            "verified": {
                "state": "pass",
                "runs": len(run_dirs),
                "passed_theorems": passed_theorems,
                "blocks_approval": False,
            },
            "evidence": evidence,
            "tier": TIER_1_BREEZE_ENCODING,
            "limits": limits,
            "data": {"runs": results},
        }

    return {
        "claimed": {"runs": len(run_dirs)},
        "verified": {
            "state": "unknown",
            "runs": len(run_dirs),
            "blocks_approval": False,
        },
        "evidence": evidence,
        "tier": TIER_UNKNOWN,
        "limits": limits,
        "data": {"runs": results},
    }
