"""Editor facade (registry entry B1): toolset calls, in-editor Python, captures.

Contracts baked in from hard lessons:
- `run_py` parses the editor Python result as JSON and surfaces raw text on
  failure instead of swallowing it (B1).
- In-editor Python returns ONLY the last top-level expression's value, and
  `time.sleep` is banned inside it (registry H4) — snippets must end with a
  bare `json.dumps(...)` expression, and polling happens out here.
- `capture` decodes the tool's inline base64 image, writes the file itself,
  and returns {saved, bytes}; a capture with no image is an error.

Shapes verified against the proving-ground originals (`p9_lib.py`) in the
Pass 14 G3 diff (docs/SYNC-GAPS.md):
- `run_py` calls toolset
  `editor_toolset.toolsets.python_scripting.PythonScriptingTools`, tool
  `execute_python`, with {"script": {"content": code, "language": "Python"}}
  — a structured script object, no `code` key. The toolset/tool names are
  hardcoded exactly as the original hardcodes them; `discover_python_tool`
  remains as a fallback for builds where they differ (B2: never ASSUME the
  surface — but the proven default is the recorded one).
- `capture` sends NO arguments ({}) to CaptureEditorImage; the image comes
  back inline and is decoded here, as the original does.
"""
from __future__ import annotations

import base64
import json

from .client import UEClient, UEClientError

# The exact Python-execution tool the proving ground uses (p9_lib.run_py).
PYTHON_TOOLSET = "editor_toolset.toolsets.python_scripting.PythonScriptingTools"
PYTHON_TOOL = "execute_python"

# The capture tool (registry B1/G4 route).
CAPTURE_TOOLSET = "EditorToolset.EditorAppToolset"
CAPTURE_TOOL = "CaptureEditorImage"


class Editor:
    def __init__(self, client: UEClient):
        self.client = client

    def call(self, toolset: str, tool: str, args: dict | None = None) -> dict:
        """One MCP toolset call (B1's `call`)."""
        return self.client.call_tool(toolset, tool, args or {})

    # -- in-editor Python ----------------------------------------------------
    def discover_python_tool(self) -> tuple[str, str]:
        """Find the build's Python-execution tool by discovery (B2 fallback).

        The proven default is (PYTHON_TOOLSET, PYTHON_TOOL) — the names the
        proving-ground original hardcodes. Use discovery only when a build
        does not expose them.
        """
        toolsets = self.client.describe_toolsets()
        names: list[str] = []
        raw = json.dumps(toolsets)
        for chunk in raw.replace('"', " ").split():
            if "ython" in chunk and "." in chunk:
                names.append(chunk.strip(","))
        for ts in dict.fromkeys(names):
            try:
                tools = self.client.describe_tools(ts)
            except UEClientError:
                continue
            for t in tools.get("tools", []) if isinstance(tools, dict) else []:
                name = t.get("name", "") if isinstance(t, dict) else ""
                if "execute" in name.lower() and "python" in name.lower():
                    return (ts, name)
                if name.lower() in ("executepython", "execute_python", "runpython"):
                    return (ts, name)
        raise UEClientError(
            "could not discover a Python-execution tool on this editor build; "
            "run describe_toolsets() and pass the toolset/tool explicitly"
        )

    def run_py(self, code: str, python_tool: tuple[str, str] | None = None) -> dict:
        """Run Python inside the editor; return the parsed JSON result (B1's `run_py`).

        `code` must end with a bare top-level `json.dumps(...)` expression —
        that value is the only thing the editor returns (H4). The call shape
        matches the proving-ground original: a structured script object,
        {"script": {"content": code, "language": "Python"}}.
        """
        toolset, tool = python_tool or (PYTHON_TOOLSET, PYTHON_TOOL)
        result = self.client.call_tool(
            toolset, tool, {"script": {"content": code, "language": "Python"}}
        )
        if "returnValue" in result:
            # The live UE 5.9 server's execute_python result envelope carries
            # the script's return under "returnValue" (a JSON string) — the
            # shape the proving-ground original (mcp.py/p9_lib.py) reads.
            # G4 live test, 2026-12-14: without this branch the envelope was
            # returned unparsed and every run_py consumer silently broke.
            v = result["returnValue"]
            if isinstance(v, str):
                try:
                    return json.loads(v)
                except json.JSONDecodeError:
                    return {"raw_text": v}
            return v if isinstance(v, dict) else {"value": v}
        if "value" in result:
            v = result["value"]
            if isinstance(v, str):
                try:
                    return json.loads(v)
                except json.JSONDecodeError:
                    return {"raw_text": v}
            return {"value": v}
        if "raw_text" in result:
            try:
                return json.loads(result["raw_text"])
            except json.JSONDecodeError:
                pass
        return result

    # -- captures --------------------------------------------------------------
    def capture(self, path: str) -> dict:
        """Capture the editor viewport to `path`; returns {saved, bytes} (B1's `capture`).

        Sends NO arguments, exactly like the proving-ground original: the
        tool returns the image inline as a base64 image content block, this
        helper decodes it and writes the file itself. NOTE (registry G4):
        this photographs whatever window covers the viewport, and
        SceneCapture2D has a one-frame lag + renders foliage near-black;
        use for placement proof, not color verdicts.
        """
        result = self.client.call_tool_raw(CAPTURE_TOOLSET, CAPTURE_TOOL, {})
        b64 = _extract_image_b64(result)
        if b64 is None:
            raise UEClientError(f"capture returned no inline image block: {str(result)[:200]}")
        data = base64.b64decode(b64)
        with open(path, "wb") as f:
            f.write(data)
        return {"saved": path, "bytes": len(data)}


def _extract_image_b64(result: dict) -> str | None:
    """Pull the base64 payload out of a CaptureEditorImage result.

    Primary shape (per the G3 diff): an MCP image content block
    {"type": "image", "data": "<base64>", ...}. Fallback: a JSON text block
    carrying an "image" field with the base64 payload.
    """
    for block in result.get("content") or []:
        if block.get("type") == "image" and block.get("data"):
            return block["data"]
    for block in result.get("content") or []:
        if block.get("type") == "text":
            try:
                parsed = json.loads(block.get("text", ""))
            except json.JSONDecodeError:
                continue
            if isinstance(parsed, dict) and parsed.get("image"):
                return parsed["image"]
    return None
