"""treebridge_helpers — verified Python helpers for driving Unreal Editor via its MCP server.

Packaging of the helper library seeded as `p9_lib.py` / `mcp.py` on the
TreeWorld proving ground (registry entries B1/B2 in TOOLS-REGISTRY.md). Every helper
reads back and asserts: the dominant agent failure mode in this stack is silent
success, so a helper that cannot verify its work raises instead of returning a shrug.

SYNC STATUS: the originals (Razer, C:\\Users\\cloud\\tree-ue\\) were diffed against
this package in Pass 14 (docs/SYNC-GAPS.md G3) and the material differences are
corrected as of pack 0.1.1: run_py/capture argument shapes match the originals,
the transport layer mirrors mcp.py's never-raises envelope contract (the pack's
one deliberate divergence — raising at the semantic layer — is documented in
client.py), and pack-only code (verify.py, describe wrappers) is marked as such.
"""

from .client import UEClient, UEClientError
from .editor import Editor
from .verify import compile_log_scan, find_latest_editor_log, heightmap_census

__all__ = [
    "UEClient",
    "UEClientError",
    "Editor",
    "compile_log_scan",
    "find_latest_editor_log",
    "heightmap_census",
]

__version__ = "0.1.1"
