"""Offline scorer for unassisted_hour. Never import the XOD job matcher or inference engine."""
import csv
import json
from pathlib import Path
import sys

from continuous_shortlist import batch


def score(path, complete):
    rows = [json.loads(line) for line in (path/"trace.jsonl").read_text().splitlines()]
    assert rows
    end = active = gap = raw = tool = invalid = raw_top = tool_top = 0
    output = []
    for index, row in enumerate(rows):
        assert row["group"] == index and end <= row["start"] < row["end"]
        gap = max(gap, row["start"]-end)
        end = row["end"]
        active += end-row["start"]
        stack, limit = [("Python",3), ("Java",2), ("Python",4), ("Java",3)][(index//24)%4]
        assert (row["stack"],row["years"]) == (stack,limit)
        if index % 24 == 0:
            candidates = []
            model_jobs = []
        jobs = batch(index)
        def key(j):
            return (-j["pay"],j["years"],j["id"])
        pool = [job for job in jobs if job["stack"] == stack and job["years"] <= limit and job["mode"] == "remote"]
        if pool:
            winner = min(pool,key=key)
            candidates.append(winner)
            expected = jobs.index(winner)+1
        else:
            expected = 0
        if row["raw"]:
            model_jobs.append(jobs[row["raw"]-1])
        def shortlist(group):
            return [job["id"] for job in sorted(group,key=key)[:5]]
        assert row["raw_top"] == shortlist(model_jobs)
        goal = shortlist(candidates)
        raw_top += row["raw_top"] == goal
        tool_top += row["tool_top"] == goal
        invalid += row["raw"] is None
        raw += row["raw"] == expected
        tool += row["tool"] == expected
        output.append([index, stack, limit, round(end,3), row["tokens"], row["raw"], row["tool"], expected,
                       row["raw_top"] == goal, row["tool_top"] == goal, row["compacted"]])
    summary = dict(groups=len(rows), raw_correct=raw, tool_correct=tool, unparsed=invalid,
                   raw_shortlist_matches=raw_top, tool_shortlist_matches=tool_top,
                   tokens=sum(r["tokens"] for r in rows), compacted=sum(r["compacted"] for r in rows),
                   criteria_changes=(len(rows)-1)//24, elapsed=round(end,3), in_requests=round(active,3),
                   max_gap=round(gap,3), model=rows[0]["model"])
    print(json.dumps(summary))
    if complete:
        assert end >= 3600 and active/end > .90 and summary["compacted"]
        with (path/"scores.csv").open("w",newline="") as f:
            writer = csv.writer(f)
            writer.writerow("group language max_years elapsed_s tokens model_pick tool_pick expected model_top5_ok tool_top5_ok compacted".split())
            writer.writerows(output)
        (path/"summary.json").write_text(json.dumps(summary,indent=2))
        assert tool == tool_top == len(rows)


if __name__ == "__main__":
    score(Path(sys.argv[1]),"--complete" in sys.argv)
