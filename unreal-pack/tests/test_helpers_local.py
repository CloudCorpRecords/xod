#!/usr/bin/env python3
"""Local unit tests for treebridge_helpers pieces that need no editor.

Run:  python3 tests/test_helpers_local.py   (exit 0 = pass)
"""
import os
import sys
import tempfile

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "helpers"))

from treebridge_helpers.verify import compile_log_scan, heightmap_census


def main() -> int:
    fails = []

    # D8: a hard cliff in one cell must be caught; smooth terrain must pass.
    cliff = [[100.0] * 8 for _ in range(8)]
    cliff[4][4] = 100.0 - 166.5
    r = heightmap_census(cliff)
    print("cliff census:", r)
    if r["ok"] or r["steps_over_threshold"] < 1 or abs(r["max_step_m"] - 166.5) > 0.01:
        fails.append("cliff census wrong")

    smooth = [[100.0 + (r * 0.5) + (c * 0.25) for c in range(8)] for r in range(8)]
    r = heightmap_census(smooth)
    print("smooth census:", r)
    if not r["ok"]:
        fails.append("smooth census wrong")

    # L6: compile failures detected; clean log passes.
    with tempfile.TemporaryDirectory() as td:
        p = os.path.join(td, "x.log")
        with open(p, "w") as f:
            f.write("ok line\nFailed to compile Material M_X\nFailed to compile Material M_Y\n")
        r = compile_log_scan(p)
        print("dirty log scan:", r["ok"], r["failure_count"])
        if r["ok"] or r["failure_count"] != 2:
            fails.append("dirty log scan wrong")
        with open(p, "w") as f:
            f.write("all good\n")
        r = compile_log_scan(p)
        if not r["ok"]:
            fails.append("clean log scan wrong")

    print("FAILURES:", fails if fails else "none")
    return 1 if fails else 0


if __name__ == "__main__":
    raise SystemExit(main())
