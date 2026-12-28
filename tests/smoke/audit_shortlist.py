"""Recalculate all eligibility decisions offline, including the uncorrected score."""
import csv
import json
import sys
from pathlib import Path

from continuous_shortlist import batch


def audit(folder):
    report = json.loads((folder / "result.json").read_text(encoding="utf8"))
    records = [json.loads(line) for line in (folder / "trace.jsonl").read_text(encoding="utf8").splitlines()]
    assert len(records) == report["groups"] and report["complete"]
    end = active = gap = tokens = exact = invalid = fallback = 0
    winners, export = [], []
    for i, row in enumerate(records):
        assert row["group"] == i and end <= row["start"] < row["end"]
        gap = max(gap, row["start"] - end)
        end = row["end"]
        active += end - row["start"]
        tokens += row["usage"]["total_tokens"]
        fallback += row["fallback"]
        options = batch(i)
        candidates = [r for r in options if (r["mode"], r["stack"]) == ("remote", "Python") and r["years"] < 4]
        def weight(r):
            return (-r["pay"], r["years"], r["id"])
        best = min(candidates, key=weight, default=None)
        label = options.index(best) + 1 if best else 0
        if best:
            winners.append(best)
        assert label == row["reference"] and row["shortlist"] == sorted(winners, key=weight)[:5]
        correct = row["decision"] == label
        assert correct == row["correct"] and correct != row["corrected"]
        exact += correct
        invalid += row["decision"] is None
        export.append([i, round(row["start"], 3), round(end, 3), row["decision"], label, correct,
                       row["usage"]["total_tokens"], row["compacted"], row["fallback"], row["model"]])
    assert (exact, invalid) == (report["correct"], report["unparsed"])
    assert abs(active-report["model_request_seconds"]) < 0.001
    assert abs(end-report["elapsed"]) < 0.001
    if not report.get("sample"):
        assert end >= 3600 and active / end >= .9
    with (folder / "audit.csv").open("w", encoding="utf8", newline="") as file:
        writer = csv.writer(file)
        writer.writerow("group start_s end_s raw_choice expected correct tokens packed_shorter fallback model".split())
        writer.writerows(export)
    print(folder.name, len(records), "groups", exact, "correct", invalid, "unparsed",
          tokens, "tokens", round(end, 3), "seconds", round(active, 3), "in calls",
          round(gap, 3), "max gap", fallback, "fallbacks")


if __name__ == "__main__":
    for path in sys.argv[1:]:
        audit(Path(path))
