"""Read-only recovery from a durable, chat-scoped activity receipt."""
import asyncio
import json
from pathlib import Path
import re
from contextlib import closing

from app.services import activity, storage, run_observability as obs

VERIFY = re.compile(r"(?:please )?(?:verify|check|recheck|double[- ]check) (?:the |my |your )?last (?:write|export|file(?: you (?:saved|wrote))|saved file)[.!?]?", re.I)
CONTINUE = re.compile(r"(?:please )?(?:continue|resume|finish checking|pick up where you left off)[.!]?", re.I)


def latest(owner):
    # Activity IDs are random, not sortable timestamps. Never fall back to an
    # older success if the latest attempt failed, was undone or lacks proof.
    with closing(activity._conn()) as conn:
        row = conn.execute("SELECT ok, undone_at, undo FROM activity WHERE origin=? "
                           "AND tool='computer_write_file' ORDER BY ts DESC, rowid DESC LIMIT 1",
                           (owner,)).fetchone()
    if not row or not row["ok"] or row["undone_at"] is not None:
        return None
    receipts = [op for op in json.loads(row["undo"]) if op.get("kind") == "write_file" and op.get("turn")]
    return receipts[0] if len(receipts) == 1 else None


def lookup(query, workspace):
    explicit = VERIFY.fullmatch(query)
    owner = activity.origin.get()
    missing = "I couldn't establish a verified write in this chat. No file was changed."
    if not owner.startswith("chat:") or not activity.chat_turn.get():
        return missing if explicit else None
    export = None
    if not explicit:
        # Only a crashed turn with no assistant reply and an exact export plan
        # qualifies for a bare continuation. Other jobs keep normal routing.
        if not CONTINUE.fullmatch(query):
            return None
        with closing(storage.get_db_connection()) as conn:
            turns = conn.execute("SELECT id,role,content FROM messages WHERE session_id=? "
                                 "ORDER BY created_at DESC,rowid DESC LIMIT 2", (owner[5:],)).fetchall()
        if (len(turns) != 2 or turns[0]["id"] != activity.chat_turn.get() or turns[1]["role"] != "user"):
            return None
        from app.agent.record_export import plan
        export = plan(turns[1]["content"])
        if not export:
            return None
    op = latest(owner)
    if not op or (export and (op["turn"] != turns[1]["id"] or not op.get("exclusive"))):
        return missing
    if not workspace or not Path(workspace).is_absolute():
        return "Select the original folder to verify the file. Nothing was changed."
    root = Path(workspace).resolve(strict=True)
    path = Path(op["verified_path"])
    if (not root.is_dir() or root != Path(op["workspace"]) or not path.is_absolute() or path.parent != root
            or path != Path(op["path"]) or path.is_symlink() or path.resolve(strict=True) != path
            or not path.is_file() or (export and path.name != export.output)):
        return "I couldn't confirm the original file in the selected folder. Nothing was changed."
    return path, op["verified_sha256"], export


async def recover(query, workspace, execute):
    """No model or replay, even on read failure. Preserve normal read controls."""
    try:
        target = await asyncio.to_thread(lookup, query, workspace)
    except Exception:
        target = "I couldn't verify the original file or its activity record. Nothing was changed."
    if target is None:
        return
    if isinstance(target, str):
        yield {"type": "content", "content": target}
        yield {"type": "done"}
        return
    path, expected, export = target
    name, cid = "computer_read_file", "recover_read"
    args = {"filepath": path.name, "verify_bytes": True}
    yield {"type": "tool_call", "name": name, "args": args, "id": cid}
    # A long CSV normally returns a preview. A verified interrupted export
    # needs the whole bounded file to recompute its summary after a restart.
    from app.agent.tabular_evidence import joint_read
    token = joint_read.set(path.name if export else None)
    try:
        result = await obs.execute_tool(name, args, cid, execute)
    except Exception:
        result = {}
    finally:
        joint_read.reset(token)
    result = result if isinstance(result, dict) else {}
    valid = (result.get("success") is True and not any(result.get(k) for k in
             ("error", "is_truncated", "sliced_range", "needs_approval", "refused"))
             and result.get("filepath") == str(path) and bool(result.get("sha256")))
    ok = bool(valid and expected and result["sha256"] == expected)
    summary = "Verified the saved bytes." if ok else "Could not confirm the saved bytes."
    yield {"type": "tool_result", "name": name, "id": cid, "summary": summary, "data": {"success": ok}}
    if result.get("needs_approval"):
        yield {"type": "approval_hold", "data": result}
    answer = f"I couldn't verify {path.name}. I didn't change it."
    if ok:
        answer = f"I reopened {path.name} and verified it matches the original write. No second write was needed."
        if export:
            try:
                answer = export.summary(result["content"]) + "\n\n" + answer
            except (TypeError, KeyError, ValueError, AttributeError):
                ok = False
                answer = "The file matches the write, but I couldn't confirm the requested fields."
    elif valid:
        answer = f"{path.name} changed after writing. I left the newer contents untouched."
    yield {"type": "tool_call", "name": "xod_self_check", "id": "recover_check", "args": {}}
    yield {"type": "tool_result", "name": "xod_self_check", "id": "recover_check",
           "summary": answer, "data": {"done": ok, "proof": answer if ok else "", "missing": "" if ok else answer}}
    yield {"type": "content", "content": answer}
    yield {"type": "done"}
