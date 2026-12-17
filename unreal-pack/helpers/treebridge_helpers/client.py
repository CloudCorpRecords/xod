"""Raw client for Unreal Editor's built-in MCP server (registry entry B2).

No SDK needed: the editor's MCP server speaks JSON-RPC over loopback HTTP.
Handshake: `initialize` -> session id -> `tools/call` naming the server's
`call_tool` meta-tool, which dispatches to (toolset_name, tool_name, arguments).
`describe_toolsets` / `describe_tools` enumerate what a given engine build
actually exposes — that surface differs per build and must never be assumed,
so this client exposes discovery as a first-class operation.

Error contract (aligned with the proving-ground original, `mcp.py`, in the
Pass 14 G3 diff — docs/SYNC-GAPS.md):

- The transport layer NEVER raises. `rpc()` returns the full JSON-RPC
  envelope as a dict, exactly like the original: HTTP failures come back as
  {"http_error": <status>, "body": ...} and empty bodies as
  {"empty": True, "ctype": ...}. Callers written against the original's
  `rpc()` (inspecting the envelope, using .get("result")) work unchanged.
- SSE responses are parsed per the original: every `data:` line is decoded;
  a single event is returned as that event's dict, several events as
  {"events": [...]}.
- DELIBERATE DIVERGENCE (and why): the semantic layer — `call_tool`,
  `describe_toolsets`, `describe_tools` — converts those sentinel envelopes
  into UEClientError raises. The original left envelope inspection to every
  caller; in the pack, a helper that forgets to check would silently treat
  a failed call as a successful empty result, and silent success is the
  dominant failure mode in this stack (registry B2: an empty result body is
  a FAILURE, not an empty success). Code that wants the original's
  inspect-it-yourself behavior should call `rpc()` directly.
"""
from __future__ import annotations

import json
import urllib.request
import urllib.error


class UEClientError(RuntimeError):
    pass


class UEClient:
    def __init__(self, url: str = "http://127.0.0.1:8123/mcp", timeout: float = 120.0):
        self.url = url
        self.timeout = timeout
        self.session_id: str | None = None
        self._req_id = 0

    # -- transport (never raises; mirrors the proving-ground mcp.py) --------
    def _post(self, payload: dict) -> dict:
        data = json.dumps(payload).encode("utf-8")
        req = urllib.request.Request(self.url, data=data, method="POST")
        req.add_header("Content-Type", "application/json")
        req.add_header("Accept", "application/json, text/event-stream")
        if self.session_id:
            req.add_header("Mcp-Session-Id", self.session_id)
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                sid = resp.headers.get("Mcp-Session-Id")
                if sid:
                    self.session_id = sid
                ctype = resp.headers.get("Content-Type", "")
                raw = resp.read().decode("utf-8")
        except urllib.error.HTTPError as e:
            # An HTTP status WAS received: report it the original's way.
            try:
                body = e.read().decode("utf-8", errors="replace")
            except Exception:
                body = ""
            return {"http_error": e.code, "body": body}
        except urllib.error.URLError as e:
            # No HTTP response at all (editor down / connection refused).
            # There is no status to report; 0 is the pack's sentinel for
            # "transport failed before HTTP" (the original ran against a
            # live editor and had no recorded shape for this case).
            return {"http_error": 0, "body": f"editor MCP unreachable at {self.url}: {e}"}
        if not raw.strip():
            return {"empty": True, "ctype": ctype}
        # Streamable-HTTP responses may arrive as SSE frames. Parse EVERY
        # data: line, like the original: one event -> that event; several
        # -> {"events": [...]}.
        if raw.lstrip().startswith("event:") or "\ndata:" in raw or raw.lstrip().startswith("data:"):
            events = []
            for ln in raw.splitlines():
                if ln.startswith("data:"):
                    frame = ln[5:].strip()
                    if frame:
                        try:
                            events.append(json.loads(frame))
                        except json.JSONDecodeError:
                            events.append({"raw_text": frame})
            if not events:
                return {"empty": True, "ctype": ctype}
            return events[0] if len(events) == 1 else {"events": events}
        try:
            parsed = json.loads(raw)
            return parsed if isinstance(parsed, dict) else {"value": parsed}
        except json.JSONDecodeError:
            return {"raw_text": raw}

    def rpc(self, method: str, params: dict | None = None) -> dict:
        """One JSON-RPC call. Returns the FULL envelope dict; never raises.

        Transport failures are sentinel dicts ({"http_error": ...} /
        {"empty": True}); RPC-level failures ride in the envelope's
        "error" key. This is the proving-ground original's contract —
        inspect the dict, don't catch.
        """
        self._req_id += 1
        return self._post({"jsonrpc": "2.0", "id": self._req_id, "method": method, "params": params or {}})

    def notify(self, method: str, params: dict | None = None) -> None:
        self._post({"jsonrpc": "2.0", "method": method, "params": params or {}})

    # -- session -----------------------------------------------------------
    def init(self) -> dict:
        envelope = self.rpc("initialize", {
            "protocolVersion": "2025-03-26",
            "capabilities": {},
            "clientInfo": {"name": "treebridge-helpers", "version": "0.1.1"},
        })
        _raise_for_sentinel(envelope, "initialize")
        if "error" in envelope:
            raise UEClientError(f"initialize error: {envelope['error']}")
        try:
            self.notify("notifications/initialized")
        except Exception:
            pass  # some builds do not accept the notification; session id is what matters
        return envelope.get("result", {})

    # -- the meta-tool surface ---------------------------------------------
    def call_tool_raw(self, toolset_name: str, tool_name: str, arguments: dict | None = None) -> dict:
        """Dispatch one toolset call; return the raw MCP `result` dict.

        Raises UEClientError on any sentinel/error/empty outcome (the
        pack's semantic-layer divergence — see module docstring). Use this
        when a tool returns non-text content (e.g. CaptureEditorImage's
        inline image block); use call_tool for the usual JSON-text result.
        """
        envelope = self.rpc("tools/call", {
            "name": "call_tool",
            "arguments": {
                "toolset_name": toolset_name,
                "tool_name": tool_name,
                "arguments": arguments or {},
            },
        })
        _raise_for_sentinel(envelope, f"{toolset_name}.{tool_name}")
        if "error" in envelope:
            raise UEClientError(f"RPC tools/call error: {envelope['error']}")
        result = envelope.get("result", {})
        if result.get("isError"):
            raise UEClientError(f"tool call errored: {result}")
        return result

    def call_tool(self, toolset_name: str, tool_name: str, arguments: dict | None = None) -> dict:
        """Dispatch one toolset call through the server's call_tool meta-tool."""
        result = self.call_tool_raw(toolset_name, tool_name, arguments)
        return _unwrap_tool_result(result)

    # PACK-ONLY wrappers: the original's discovery surface is mcp.py's CLI
    # `tools` command (writing tools.json); these method wrappers are the
    # pack's own shape for the same describe calls (G3 diff, item 5).
    # LIVE-VERIFIED shapes (G4, UE 5.9, 2026-12-14): the server's meta-tools
    # are list_toolsets {} -> PLAIN TEXT bullet list ("- Name: description"),
    # describe_toolsets {toolset_names: [..], include_schemas} -> JSON
    # {"toolsets": {name: {name, version, description, tools: [...]}}}, and
    # describe_tools {tool_names: [..]} describes TOOLS by full name — it is
    # NOT a per-toolset listing. The v0.1.1 wrappers guessed the pre-release
    # shapes (describe_toolsets {} / describe_tools {toolset_name}) and both
    # errored against the real server; the wrappers below are the fix.
    def describe_toolsets(self) -> dict:
        """Enumerate the toolsets this editor build exposes (names only)."""
        result = self._meta_call("list_toolsets", {})
        unwrapped = _unwrap_tool_result(result)
        text = unwrapped.get("raw_text") if isinstance(unwrapped, dict) else None
        if text:
            names = [
                line[2:].split(":", 1)[0].strip()
                for line in text.splitlines()
                if line.startswith("- ")
            ]
            return {"toolsets": names, "count": len(names)}
        return unwrapped

    def describe_tools(self, toolset_name: str) -> dict:
        """Describe one toolset: its tools, with schemas (live-verified shape)."""
        result = self._meta_call(
            "describe_toolsets",
            {"toolset_names": [toolset_name], "include_schemas": True},
        )
        unwrapped = _unwrap_tool_result(result)
        toolsets = unwrapped.get("toolsets") if isinstance(unwrapped, dict) else None
        if isinstance(toolsets, dict) and toolset_name in toolsets:
            return toolsets[toolset_name]
        return unwrapped

    def _meta_call(self, name: str, arguments: dict) -> dict:
        envelope = self.rpc("tools/call", {"name": name, "arguments": arguments})
        _raise_for_sentinel(envelope, name)
        if "error" in envelope:
            raise UEClientError(f"RPC tools/call error: {envelope['error']}")
        result = envelope.get("result", {})
        if result.get("isError"):
            raise UEClientError(f"tool call errored: {result}")
        return result


def _raise_for_sentinel(envelope: dict, what: str) -> None:
    """Convert the transport layer's sentinel dicts into UEClientError.

    This is the pack's deliberate divergence from the original mcp.py (which
    left sentinel inspection to callers) — see the module docstring.
    """
    if "http_error" in envelope:
        code = envelope["http_error"]
        body = envelope.get("body", "")
        if code == 0:
            # The sentinel body already reads "editor MCP unreachable at ...".
            raise UEClientError(body or "editor MCP unreachable")
        raise UEClientError(f"editor MCP HTTP {code} on {what}: {body}")
    if envelope.get("empty"):
        raise UEClientError(
            f"editor MCP returned an empty body for {what} (treated as failure, per registry B2)"
        )
    if "events" in envelope:
        raise UEClientError(f"editor MCP returned a multi-event SSE stream for {what}; use rpc() and inspect it")


def _unwrap_tool_result(result: dict) -> dict:
    """MCP tools/call results carry content blocks; the UE server returns JSON text."""
    content = result.get("content") or []
    texts = [c.get("text", "") for c in content if c.get("type") == "text"]
    if not texts or not any(t.strip() for t in texts):
        raise UEClientError("tool call returned empty content (treated as failure, per registry B2)")
    joined = "\n".join(texts)
    try:
        parsed = json.loads(joined)
        return parsed if isinstance(parsed, dict) else {"value": parsed}
    except json.JSONDecodeError:
        return {"raw_text": joined}
