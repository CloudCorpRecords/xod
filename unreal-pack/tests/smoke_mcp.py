#!/usr/bin/env python3
"""Smoke test: start the pack MCP server over stdio, list tools, call three.

Calls exercised:
1. scan_compile_log on a synthetic log WITH a failure  -> ok:false, count 1
2. scan_compile_log on a clean synthetic log           -> ok:true
3. treebridge_set_variable_default (a stub)            -> ok:false, not_implemented
4. census_actors with no editor running                -> ok:false, editor_unreachable

Run with the pack venv:  .venv/bin/python tests/smoke_mcp.py
"""
import asyncio
import json
import os
import sys
import tempfile

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "helpers"))

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client


def _text(result) -> dict:
    return json.loads(result.content[0].text)


async def main() -> int:
    server_py = os.path.join(os.path.dirname(__file__), "..", "mcp-server", "src")
    params = StdioServerParameters(
        command=sys.executable,
        args=["-m", "xod_unreal_mcp"],
        env={**os.environ, "PYTHONPATH": os.path.abspath(server_py)},
    )
    failures = []
    async with stdio_client(params) as (read, write):
        async with ClientSession(read, write) as session:
            await session.initialize()
            tools = await session.list_tools()
            names = [t.name for t in tools.tools]
            print(f"TOOLS ({len(names)}):")
            for n in names:
                print(f"  - {n}")

            with tempfile.TemporaryDirectory() as td:
                bad = os.path.join(td, "bad.log")
                with open(bad, "w") as f:
                    f.write("LogInit: Display: engine up\n")
                    f.write("LogMaterial: Warning: Failed to compile Material /Game/X.M_X\n")
                good = os.path.join(td, "good.log")
                with open(good, "w") as f:
                    f.write("LogInit: Display: engine up\n")

                r = _text(await session.call_tool("scan_compile_log", {"log_path": bad}))
                print("\nscan_compile_log(bad) ->", json.dumps(r))
                if not (r["ok"] is False and r["failure_count"] == 1):
                    failures.append("bad-log scan verdict wrong")

                r = _text(await session.call_tool("scan_compile_log", {"log_path": good}))
                print("scan_compile_log(good) ->", json.dumps(r))
                if r["ok"] is not True:
                    failures.append("good-log scan verdict wrong")

            r = _text(await session.call_tool("treebridge_set_variable_default", {}))
            print("stub call ->", json.dumps(r))
            if not (r["ok"] is False and r["error"] == "not_implemented"):
                failures.append("stub contract wrong")

            r = _text(await session.call_tool("census_actors", {}))
            print("census_actors (no editor) ->", json.dumps(r))
            if not (r["ok"] is False and r["error"] == "editor_unreachable"):
                failures.append("unreachable-editor contract wrong")

    if failures:
        print("\nSMOKE FAILURES:", failures)
        return 1
    print("\nSMOKE OK")
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
