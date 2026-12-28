"""External-world import pipeline — stage tools (pass 38, CDMX proof case).

the maintainer's workflow thesis (2026-12-16): build worlds ELSEWHERE (web games,
external tools, generated content), bring them into Unreal, set them up,
deploy. This module is the repeatable front of that pipeline; the registry
entry is the recipe. Stages:

  1 intake            clone/copy the source world into a scratch area,
                      record origin + license.
  2 format check      THIS MODULE: classify every payload file by magic
                      bytes (not extension), size the classes, name the
                      conversion route per class.
  3 convert           glTF/GLB pass through; FBX pass through; Blender
                      sources export via Blender headless; custom binary
                      packs STOP here with a named decode follow-on —
                      never fabricate a look-alike.
  4 import            UE Interchange, fixed settings, /Game/<World>/.
  5 scale/units       measure imported bounds vs the source's stated
                      extent; apply ONE documented factor.
  6 collision+guard   placement_guard over starts and placed pieces.
  7 mode wiring       level + GameMode + mode-select entry.
  8 verify            photo_proof frames, looked at; PIE playable check.

inspect_world() is stage 2: pure Python, runs on any host (VM or Razer),
no Unreal needed.
"""

from __future__ import annotations

import json
import os

_MAGICS = [
    (b"glTF", "glb (binary glTF)"),
    (b"Kaydara FBX Binary", "fbx (binary)"),
    (b"BLENDER", "blend (Blender source)"),
    (b"\x89PNG\r\n\x1a\n", "png texture"),
    (b"\xff\xd8\xff", "jpeg texture"),
    (b"DDS ", "dds texture"),
    (b"PK\x03\x04", "zip archive"),
    (b"\x1f\x8b", "gzip"),
    (b"OggS", "ogg audio"),
    (b"RIFF", "riff (wav/webp)"),
]

_EXT_KIND = {
    ".gltf": "gltf (json)", ".glb": "glb (binary glTF)", ".fbx": "fbx",
    ".obj": "obj mesh", ".blend": "blend (Blender source)",
    ".bin": "binary pack (inspect magic)", ".pack": "binary pack (inspect magic)",
    ".dat": "binary pack (inspect magic)", ".mesh": "binary pack (inspect magic)",
    ".ktx": "ktx texture", ".ktx2": "ktx2 texture", ".basis": "basis texture",
    ".webp": "webp texture", ".png": "png texture", ".jpg": "jpeg texture",
    ".json": "json data", ".md": "doc", ".txt": "text",
}


def _sniff(path: str) -> str | None:
    try:
        with open(path, "rb") as f:
            head = f.read(32)
    except OSError:
        return None
    for magic, kind in _MAGICS:
        if head.startswith(magic):
            return kind
    if head.startswith(b"{") or head.startswith(b"["):
        return "json data"
    return None


def inspect_world(root: str, top_n: int = 25) -> dict:
    """Classify a cloned external world: payload kinds by magic bytes,
    sizes, the biggest files, and the likely conversion route per kind."""
    kinds: dict[str, dict] = {}
    biggest: list[tuple[int, str, str]] = []
    total = 0
    for dirpath, _dirs, files in os.walk(root):
        for name in files:
            path = os.path.join(dirpath, name)
            try:
                size = os.path.getsize(path)
            except OSError:
                continue
            total += size
            ext = os.path.splitext(name)[1].lower()
            kind = _sniff(path) or _EXT_KIND.get(ext, "unknown (%s)" % (ext or "no ext"))
            k = kinds.setdefault(kind, {"count": 0, "bytes": 0})
            k["count"] += 1
            k["bytes"] += size
            biggest.append((size, os.path.relpath(path, root), kind))
    biggest.sort(reverse=True)
    routes = {}
    for kind in kinds:
        if kind.startswith("glb") or kind.startswith("gltf") or kind.startswith("fbx") or kind.startswith("obj"):
            routes[kind] = "direct: UE Interchange import"
        elif kind.startswith("blend"):
            routes[kind] = "convert: Blender headless export to glTF/FBX"
        elif "texture" in kind:
            routes[kind] = "direct: import as texture / carried by the mesh format"
        elif kind.startswith("binary pack"):
            routes[kind] = "STOP: custom pack — decode is a named follow-on, do not fabricate"
        else:
            routes[kind] = "inspect manually"
    return {
        "root": root,
        "total_bytes": total,
        "kinds": kinds,
        "biggest": [{"path": p, "bytes": s, "kind": k} for s, p, k in biggest[:top_n]],
        "routes": routes,
    }


if __name__ == "__main__":
    import sys
    print(json.dumps(inspect_world(sys.argv[1]), indent=1))
