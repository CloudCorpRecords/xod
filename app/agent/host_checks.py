"""Answer fully specified local status requests without model access to host payloads."""
import asyncio
import json
import re

from app.agent import planner_context

SYSTEM = "computer_inspect_system"
JOBS = "computer_list_jobs"
FIELDS = {
    "cpu": r"cpu (?:load|usage|utilization)",
    "disk": r"(?:free |available )?(?:disk|storage) space(?: left| free| available)?",
    "memory": r"(?:free |available )?(?:ram|memory)(?: usage| available| free)?",
    "jobs": r"(?:xod )?(?:running )?background jobs",
}
FILL = re.compile(r"\b(?:can|could|you|please|check|tell|show|list|me|my|the|and|then|what|is|are|how|much|do|i|have|on|this|computer|current|right|now)\b|[,?.!]")


def resolve(query):
    if len(query) > 220 or "\n" in query:
        return
    text = " ".join(query.lower().split())
    if not re.search(r"\b(?:show|check|list|tell|what|how)\b", text):
        return
    found = []
    for field, pattern in FIELDS.items():
        match = re.search(r"\b(?:" + pattern + r")\b", text)
        if match:
            found.append((match.start(), field))
            text = text[:match.start()] + " " * len(match[0]) + text[match.end():]
    if not found or FILL.sub("", text).strip():
        return
    groups = {}
    for _, field in sorted(found):
        groups.setdefault(JOBS if field == "jobs" else SYSTEM, []).append(field)
    return groups


def plan(groups):
    from app.agent.tools import TOOL_DEFINITIONS
    from app.services.workers import READ_ONLY_TOOLS
    schemas = {f["name"]: f["parameters"] for item in TOOL_DEFINITIONS
               if (f := item["function"])["name"] in (SYSTEM, JOBS)
               and f["name"] in READ_ONLY_TOOLS and not f["parameters"].get("properties")}
    return planner_context.parse(json.dumps({"steps": list(groups)}), schemas)


def render(field, data):
    if not isinstance(data, dict) or data.get("error") or data.get("success") is False:
        return
    if field == "jobs":
        rows = data.get("jobs")
        if not isinstance(rows, list):
            return
        if not rows:
            return "No XOD background jobs."
        lines = []
        for row in rows:
            if not isinstance(row, dict) or not all(isinstance(row.get(k), str) and row[k].strip()
                                                    for k in ("name", "status")):
                return
            label = " ".join((row["name"] + " — " + row["status"]).split())
            lines.append("- " + re.sub(r"[^\w .—-]", "_", label)[:160])
        return f"XOD background jobs ({len(rows)})\n" + "\n".join(lines[:50]) + (
            f"\nShowing 50 of {len(rows)}." if len(rows) > 50 else "")
    if field == "cpu":
        value = data.get("cpu_percent")
        if type(value) in (float, int) and 0 <= value <= 100:
            return f"CPU usage {value}%."
        return
    stats = data.get(field)
    if isinstance(stats, dict):
        free, total = stats.get("free_gb"), stats.get("total_gb")
        if (type(free) in (int, float) and type(total) in (int, float)
                and 0 <= free <= total < float("inf") and total > 0):
            label = "Home drive" if field == "disk" else "RAM"
            return f"{label} — {free} GiB free of {total} GiB, {total-free:.2f} GiB used."


async def stream(groups, execute, workspace, *, proposed=None):
    expected = plan(groups)
    def actions(plan):
        return [(s.get("tools"), s.get("tool_args")) for s in plan.get("plan_steps", [])]
    if not expected or (proposed is not None and (
            proposed.get("decision") != "execute_plan" or actions(proposed) != actions(expected))):
        yield {"type":"content", "content":"I couldn't verify the requested checks."}
        yield {"type":"done"}
        return
    steps = [dict(step, id=i, status="pending") for i, step in enumerate(expected["plan_steps"], 1)]
    yield {"type":"plan", "title":"Check this computer", "steps":steps}
    for step in steps:
        name = step["tools"][0]
        yield {"type":"plan_step", "step_id":step["id"], "status":"in_progress"}
        try:
            args = {"summary_only": True} if name == SYSTEM else {}
            data = await asyncio.wait_for(execute(name, args, active_workspace_path=workspace), 15)
        except Exception:
            data = None
        failed = False
        for field in groups[name]:
            text = render(field, data)
            if not text:
                failed = True
                text = f"Could not verify {field}."
            yield {"type":"content", "content":text + "\n\n"}
        yield {"type":"plan_step", "step_id":step["id"], "status":"failed" if failed else "completed"}
    yield {"type":"done"}
