"""
Working record smoke test: the file-backed continuity layer ported from
Tree's discipline (2026-12-08).

Covers, deterministically and with a throwaway data folder:
  1. The service creates journal/, MEMORY.md and RULES.md on first use.
  2. Journal entries and rough notes land in today's journal file.
  3. Curated lines land in MEMORY.md; standing rules land in RULES.md
     and an exact duplicate rule is not written twice.
  4. The session-start brief carries rules, curated memory, the journal,
     and the summaries-are-pointers notice.
  5. The instruction layer: every persona prompt carries the WORKING
     DISCIPLINE section.
  6. The tool layer: journal_write, working_brief, standing_rule and
     curate_memory are defined and execute through execute_tool.

  .venv/bin/python tests/smoke/run_working_record_test.py
"""
import asyncio
import os
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

TMP = Path(tempfile.mkdtemp(prefix="xod-working-record-"))
os.environ["XOD_DATA_DIR"] = str(TMP)

results = []


def check(name, ok, detail=""):
    results.append((name, ok))
    print(f"{'PASS' if ok else 'FAIL'}  {name}" + (f"  -- {detail}" if detail and not ok else ""))


def main():
    from app.services import working_record as wr

    # 1. Files are created on first use, inside the throwaway data dir.
    st = wr.stats()
    check("record files created in data dir",
          Path(st["memory_path"]).exists() and Path(st["rules_path"]).exists()
          and Path(st["journal_dir"]).is_dir() and str(TMP) in st["memory_path"])

    # 2. Journal entry and rough note.
    p = wr.append_journal("Did the thing. Verified it at the destination.")
    text = p.read_text(encoding="utf-8")
    check("journal entry written", "Did the thing." in text)
    wr.append_journal("Half-formed plan: maybe retry the import with a staging folder first. Open: does the exporter keep tags?", kind="rough")
    text = p.read_text(encoding="utf-8")
    check("rough note written as-is under its heading",
          "Rough note (unfinished)" in text and "Half-formed plan" in text and "Open:" in text)

    # 3. Curated memory and standing rules.
    wr.append_curated("The demo project lives in ~/demo-project and ships on Fridays.")
    check("curated line in MEMORY.md",
          "demo project lives in" in Path(st["memory_path"]).read_text(encoding="utf-8"))
    wr.add_rule("Keep answers under five lines unless asked for detail.")
    wr.add_rule("Keep answers under five lines unless asked for detail.")
    rules_text = Path(st["rules_path"]).read_text(encoding="utf-8")
    check("standing rule recorded once",
          rules_text.count("Keep answers under five lines") == 1)

    # 4. The brief.
    brief = wr.read_brief()
    check("brief carries rules, memory, journal, and the pointer notice",
          "Standing rules" in brief and "demo project lives in" in brief
          and "Did the thing." in brief and "pointers back to source records" in brief)

    # 5. Instruction layer.
    from app.agent.prompts import BASE_RESEARCHER_PROMPT, PERSONA_PROMPTS
    check("base prompt carries the working discipline",
          "WORKING DISCIPLINE" in BASE_RESEARCHER_PROMPT
          and "verified at the destination" in BASE_RESEARCHER_PROMPT)
    check("every persona inherits the discipline",
          all("WORKING DISCIPLINE" in v for v in PERSONA_PROMPTS.values()))

    # 6. Tool layer.
    from app.agent.tools import TOOL_DEFINITIONS, execute_tool
    names = {t["function"]["name"] for t in TOOL_DEFINITIONS}
    check("four working-record tools defined",
          {"journal_write", "working_brief", "standing_rule", "curate_memory"} <= names)

    async def run_tools():
        r1 = await execute_tool("journal_write", {"text": "Tool-layer entry.", "kind": "entry"})
        r2 = await execute_tool("standing_rule", {"text": "Always read the file back before claiming it changed."})
        r3 = await execute_tool("curate_memory", {"text": "Tool-layer curated fact."})
        r4 = await execute_tool("working_brief", {})
        return r1, r2, r3, r4

    r1, r2, r3, r4 = asyncio.run(run_tools())
    journal_text = Path(r1["path"]).read_text(encoding="utf-8") if r1.get("path") else ""
    check("tools execute and write through",
          r1.get("status") == "written" and "Tool-layer entry." in journal_text
          and r2.get("status") == "recorded" and r3.get("status") == "curated"
          and "Tool-layer curated fact." in r4.get("brief", ""))

    failed = [n for n, ok in results if not ok]
    print(f"\n{len(results) - len(failed)}/{len(results)} passed")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
