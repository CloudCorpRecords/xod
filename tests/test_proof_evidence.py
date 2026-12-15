"""Tests for app/services/proof_evidence.py (Phase 1 deterministic receipt verifier)."""
from pathlib import Path

import pytest

from app.services import proof_evidence as pe


def _make_fake_run(tmp_path: Path, *, source_file: Path, source_sha: str,
                   frozen_hash: str, report_headline: str = "# foo — breeze lane: no bug found in the encoding"):
    run_dir = tmp_path / ".code-proof" / "breeze" / "foo"
    run_dir.mkdir(parents=True)
    (run_dir / "INPUT.md").write_text(
        f"# Input\n- **Source path**: `{source_file}`\n- **SHA-256**: `{source_sha}`\n- **Entry function**: `foo`\n",
        encoding="utf-8",
    )
    (run_dir / "LEDGER.md").write_text(
        "| Construct | Class | Domain |\n"
        "|---|---|---|\n"
        "| `int` | `exact` | unbounded |\n"
        "| `float` | `under` | scaled to int; excludes NaN |\n\n"
        "## Frozen\n"
        f"frozen: {'0' * 64}\n"
        f"frozen: {frozen_hash}\n",
        encoding="utf-8",
    )
    (run_dir / "Verify.lean").write_text("-- stub\n", encoding="utf-8")
    (run_dir / "REPORT.md").write_text(
        f"{report_headline}\nPython 3.15: agreed=100, disagreed=0\n",
        encoding="utf-8",
    )
    return run_dir


def _make_fake_skill(tmp_path: Path) -> Path:
    breeze_bin = tmp_path / "skill" / "breeze" / "bin"
    breeze_bin.mkdir(parents=True)
    (breeze_bin / "breeze_check.py").write_text("#!/usr/bin/env python3\n", encoding="utf-8")
    (breeze_bin / "breeze-freeze").write_text("#!/usr/bin/env bash\n", encoding="utf-8")
    return tmp_path / "skill"


def test_parse_ledger_uses_last_frozen_hash_and_extracts_limits(tmp_path):
    p = tmp_path / "LEDGER.md"
    h1 = "a" * 64
    h2 = "b" * 64
    p.write_text(
        "| Construct | Class | Domain |\n"
        "|---|---|---|\n"
        "| `opt` | `exact` | exact |\n"
        "| `lock` | `under` | omitted in wp |\n"
        "| `div` | `divergent` | euclidean vs trunc |\n\n"
        "## Frozen\n"
        f"frozen: {h1}\n"
        f"frozen: {h2}\n",
        encoding="utf-8",
    )
    parsed = pe.parse_ledger_md(p)
    assert parsed["frozen_hash"] == h2
    assert parsed["approx_counts"] == {"exact": 1, "over": 0, "under": 1, "divergent": 1}
    assert len(parsed["limits"]) == 2
    assert any("under: lock" in x for x in parsed["limits"])
    assert any("divergent: div" in x for x in parsed["limits"])


def test_stale_source_sha_returns_unknown(tmp_path):
    src = tmp_path / "mod.py"
    src.write_text("def foo(): return 1\n", encoding="utf-8")
    run_dir = _make_fake_run(tmp_path, source_file=src, source_sha="f" * 64, frozen_hash="1" * 64)
    skill = _make_fake_skill(tmp_path)

    res = pe.verify_breeze_run(run_dir, source_path=src, skill_dir=str(skill))
    assert res["tier"] == pe.TIER_UNKNOWN
    assert res["verified"]["state"] == "unknown"
    assert res["verified"]["source_fresh"] is False
    assert res["verified"]["blocks_approval"] is False


def test_pass_yields_tier1_with_explicit_limits(tmp_path, monkeypatch):
    src = tmp_path / "mod.py"
    src.write_text("def foo(): return 1\n", encoding="utf-8")
    src_sha = pe._sha256_file(src)
    fhash = "c" * 64
    run_dir = _make_fake_run(tmp_path, source_file=src, source_sha=src_sha, frozen_hash=fhash)
    skill = _make_fake_skill(tmp_path)

    def fake_run(argv, timeout_sec, cwd, env):
        if any("breeze-freeze" in a for a in argv):
            return 0, fhash + "\n", ""
        if any("breeze_check.py" in a for a in argv):
            return 0, "breeze-check: PASS foo_ok (wp proof)\n", ""
        return 1, "", "unexpected"

    monkeypatch.setattr(pe, "_run_cmd_fn", fake_run)
    res = pe.verify_breeze_run(run_dir, source_path=src, skill_dir=str(skill))
    assert res["tier"] == pe.TIER_1_BREEZE_ENCODING
    assert res["verified"]["state"] == "pass"
    assert res["verified"]["theorem"] == "foo_ok"
    assert res["verified"]["source_fresh"] is True
    assert res["verified"]["frozen_matched"] is True
    assert res["verified"]["blocks_approval"] is False
    assert pe.BREEZE_TRUST_BOUNDARY_NOTE in res["limits"]
    assert any("under: float" in lim for lim in res["limits"])


def test_confirmed_refutation_blocks_approval(tmp_path, monkeypatch):
    src = tmp_path / "mod.py"
    src.write_text("def foo(): return 2\n", encoding="utf-8")
    src_sha = pe._sha256_file(src)
    fhash = "d" * 64
    run_dir = _make_fake_run(
        tmp_path,
        source_file=src,
        source_sha=src_sha,
        frozen_hash=fhash,
        report_headline="# foo — breeze lane: bug confirmed",
    )
    skill = _make_fake_skill(tmp_path)

    def fake_run(argv, timeout_sec, cwd, env):
        if any("breeze-freeze" in a for a in argv):
            return 0, fhash + "\n", ""
        if any("breeze_check.py" in a for a in argv):
            return 0, "breeze-check: PASS foo_not_ok (wp refutation)\n", ""
        return 1, "", "unexpected"

    monkeypatch.setattr(pe, "_run_cmd_fn", fake_run)
    agg = pe.verify_repo_proofs(tmp_path, skill_dir=str(skill))
    assert agg["tier"] == pe.TIER_REFUTED_BUG
    assert agg["verified"]["state"] == "bug_confirmed"
    assert agg["verified"]["blocks_approval"] is True
    assert agg["verified"]["confirmed_bugs"] == ["foo (foo_not_ok)"]


def test_repo_without_proofs_returns_tier0(tmp_path):
    agg = pe.verify_repo_proofs(tmp_path)
    assert agg["tier"] == pe.TIER_0_TESTS
    assert agg["verified"]["state"] == "not_present"
    assert agg["verified"]["blocks_approval"] is False


def test_live_scratch_pacer_due_receipt():
    """End-to-end check against real Lean 4 + breeze_check.py when scratch run exists."""
    scratch_run = (
        Path.home() / ".gemini" / "antigravity" / "scratch" / "code-proof-eval"
        / "breeze-trial" / ".code-proof" / "breeze" / "pacer-due"
    )
    if not scratch_run.is_dir() or pe.find_code_proof_skill() is None:
        pytest.skip("scratch pacer-due run or code-proof skill not present")
    res = pe.verify_breeze_run(scratch_run)
    assert res["tier"] == pe.TIER_1_BREEZE_ENCODING
    assert res["verified"]["state"] == "pass"
    assert res["verified"]["theorem"] == "pacer_due_ok"
    assert res["verified"]["source_fresh"] is True
    assert res["verified"]["frozen_matched"] is True


def test_repo_worker_proofcheck_dispatch_and_open_plan_block(tmp_path, monkeypatch):
    from app.services import repo_worker

    src = tmp_path / "mod.py"
    src.write_text("def foo(): return 2\n", encoding="utf-8")
    src_sha = pe._sha256_file(src)
    fhash = "e" * 64
    run_dir = _make_fake_run(
        tmp_path,
        source_file=src,
        source_sha=src_sha,
        frozen_hash=fhash,
        report_headline="# foo — breeze lane: bug confirmed",
    )
    skill = _make_fake_skill(tmp_path)

    def fake_run(argv, timeout_sec, cwd, env):
        if any("breeze-freeze" in a for a in argv):
            return 0, fhash + "\n", ""
        if any("breeze_check.py" in a for a in argv):
            return 0, "breeze-check: PASS foo_not_ok (wp refutation)\n", ""
        return 1, "", "unexpected"

    monkeypatch.setattr(pe, "_run_cmd_fn", fake_run)

    # Direct tool dispatch via repo_worker.run_tool
    res = repo_worker.run_tool("repo_proofcheck", {"run_dir": str(run_dir), "skill_dir": str(skill)})
    assert res["tier"] == pe.TIER_REFUTED_BUG
    assert res["verified"]["blocks_approval"] is True

    # open_plan hard-blocks on confirmed Breeze counterexample
    monkeypatch.setattr(repo_worker, "greenlight_check", lambda a: {
        "claimed": {}, "verified": {"state": "ok", "verdict": "GO"}, "evidence": [], "data": {}
    })
    monkeypatch.setattr(repo_worker, "racecheck", lambda a: {
        "claimed": {}, "verified": {"state": "ok", "verdict": "CLEAR"}, "evidence": [], "data": {}
    })
    monkeypatch.setattr(repo_worker, "prosecheck", lambda a: {
        "claimed": {}, "verified": {"state": "ok", "verdict": "PASS"}, "evidence": []
    })
    plan = repo_worker.open_plan({
        "repo": "example/repo",
        "issue": 42,
        "pr_body": "Short fix for issue 42.",
        "budget_remaining": 4000,
        "proof_run_dir": str(run_dir),
        "proof_skill_dir": str(skill),
    })
    assert plan["verified"]["would_open"] is False
    assert any("confirmed a bug" in b for b in plan["verified"]["blocked_by"])
    assert plan["verified"]["proof_receipt"]["tier"] == pe.TIER_REFUTED_BUG


def test_fleet_control_records_optional_proof_receipt(monkeypatch):
    from app.services import fleet_control

    logged = []
    monkeypatch.setattr(fleet_control, "mode", lambda: "act")
    monkeypatch.setattr(fleet_control, "audit", lambda rec: logged.append(rec))

    receipt = {"tier": pe.TIER_1_BREEZE_ENCODING, "theorem": "pacer_due_ok"}
    verdict = fleet_control.evaluate_fleet_card(
        "repo_pr", "ref-1", "xod", "open PR", proof_receipt=receipt
    )
    assert verdict["auto_approve"] is True
    assert verdict["proof_receipt"] == receipt
    assert logged[0]["proof_receipt"] == receipt

