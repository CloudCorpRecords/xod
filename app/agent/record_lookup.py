"""A scoped chat question about one identifier in named workspace tables."""
import asyncio
import hashlib
from pathlib import Path
import re

from app.agent.tabular_evidence import JointReads
from app.services.file_fields import CHOICE_FIELDS, FieldVerificationError, RecordChoice


def plan(text):
    if len(text) > 700:
        return None
    match = re.fullmatch(
        r"(?:what(?: is|['’]s)|(?:can you |could you |please )?(?:look up|get|check|tell me|find)) "
        r"(?:the )?((?:[^\W_]{1,32}[ _-]){0,5}(?:id|identifier|code|number|reference|sku)) "
        r"(?:for|where) (.+?) (?:in|from|using) ([\w-][\w.-]*\.(?:csv|tsv|json))[.?!]?",
        text.strip(), re.I)
    if not match:
        return None
    field, condition, name = match.groups()
    if (re.search(r"\b(?:not|or|except|instead|without|ignore|send|write|delete|upload|run|edit)\b",
                  field + " " + condition, re.I) or re.search(r"\band\b", field, re.I)
            or re.search(r"\.(?:csv|tsv|json)\b", condition, re.I)):
        return None
    # Turn a bare reference into equality, keeping additional explicit filters.
    first, *remaining = re.split(r"\s+and\s+", condition, maxsplit=1, flags=re.I)
    implicit = re.fullmatch(r"([\w -]{1,64}?)\s+#?([\w.-]{1,128})", first)
    if implicit and re.search(r"\d", implicit[2]) and not re.search(r"\bis\b", implicit[1], re.I):
        condition = " and ".join([f"{implicit[1]}={implicit[2]}", *remaining])
    return name, f"Read {name} and return the exact {field} where {condition}."


def reply_value(text):
    if (len(text) > 100 or (" " in text.strip() and not re.match(
            r"(?:(?:please )?(?:use|choose|pick|it's|it’s) |the .+ one[.!]?$)", text.strip(), re.I))):
        return None
    match = re.fullmatch(r"(?:(?:please )?(?:use|choose|pick|it's|it’s) )?(?:the )?"
                         r"([\w-]+(?: [\w-]+){0,3}?)(?: one)?[.!]?", text.strip(), re.I)
    if not match or len(match[1]) > 64 or re.search(
            r"\b(?:cancel|stop|never|no|not|don't|ignore|instead|delete|send|run|edit|write|skip|retry|or|and)\b",
            match[1], re.I):
        return None
    return match[1]


def resume(original, field, digest, value):
    lookup = plan(original)
    if (not lookup or field not in CHOICE_FIELDS or not isinstance(digest, str)
            or not re.fullmatch(r"[0-9a-f]{64}", digest)):
        return None, "Please repeat the lookup with the original filename."
    return {"goal": original, "kind": "computer", "record_lookup": lookup,
            "record_choice": (field, digest, value)}, None


def comparison(text):
    """An explicit equality check across independent records, never a join."""
    if len(text) > 700:
        return None
    match = re.fullmatch(
        r"do (?:the )?((?:[^\W_]{1,32}[ _-]){0,5}(?:id|identifier|code|number|reference|sku))s "
        r"for (.+?) match (?:across|in|between) (.+?)[.?!]?", text.strip(), re.I)
    if not match:
        return None
    field, condition, listing = match.groups()
    names = re.split(r"\s*,\s*(?:and\s+)?|\s+and\s+", listing, flags=re.I)
    if not 2 <= len(names) <= 6 or len({n.casefold() for n in names}) != len(names):
        return None
    if not all(re.fullmatch(r"[\w-][\w.-]*\.(?:csv|tsv|json)", n, re.I) for n in names):
        return None
    jobs = [plan(f"Find the {field} for {condition} in {name}") for name in names]
    return jobs if all(jobs) else None


async def _read(lookup, workspace, execute, sources, index):
    from app.agent.record_export import transient_read
    name, task = lookup
    root = Path(workspace) if workspace else None
    if (not root or not root.is_absolute() or not root.is_dir()
            or (root / name).resolve().parent != root.resolve() or (root / name).is_symlink()):
        raise FieldVerificationError("Select the folder containing the original table and try again.")
    source = (root / name).resolve()

    async def scoped(tool, arguments):
        result = await execute(tool, arguments)
        if isinstance(result, dict) and result.get("success"):
            if (result.get("refused") or result.get("error") or not result.get("filepath")
                    or Path(result["filepath"]) != source):
                return {"success": False, "error": "Unable to verify this file."}
        return result

    batch = JointReads(task, [name], scoped)
    args = {"filepath": name}
    for attempt in range(3):
        if attempt:
            await asyncio.sleep(.25 * attempt)
        call = {"name": "computer_read_file", "id": f"record_{index}_{attempt}"}
        yield {"type": "tool_call", **call, "args": args}
        result = await batch.read(call["name"], args)
        ok = (isinstance(result, dict) and result.get("success") and not result.get("error")
              and name in batch.sources)
        summary = f"Read {name} for local matching." if ok else f"Could not read {name}."
        yield {"type": "tool_result", **call, "summary": summary,
               "data": {"success": bool(ok), "summary": summary}}
        if ok or not transient_read(result):
            break
    if not ok:
        raise FieldVerificationError(batch.failure or f"I couldn't verify a complete read of {name}.")
    yield {"type": "status", "content": "Checking the matching record…"}
    sources[name] = batch.sources.pop(name)


async def compare(jobs, workspace, execute):
    from app.services.file_fields import requested_identifier
    values = {}
    sources = {}
    try:
        for index, (name, task) in enumerate(jobs):
            async for event in _read((name, task), workspace, execute, sources, index):
                yield event
            literal = requested_identifier(task, name, sources.pop(name))
            if literal is None:
                raise FieldVerificationError("Please specify the exact field and matching criteria.")
            values[name] = literal
        verdict = "All values match." if len(set(values.values())) == 1 else "The values differ."
        answer = verdict + "\n\n" + "\n".join(f"- {file}: **{value}**" for file, value in values.items())
    except RecordChoice as exc:
        answer = f"Multiple records match in {name}. Repeat the comparison with the {exc.field}."
    except FieldVerificationError as exc:
        answer = f"I couldn't compare all the files. {name}: {exc}"
    except OSError:
        answer = "I couldn't access the selected workspace."
    yield {"type": "content", "content": answer}
    yield {"type": "done"}


async def stream(lookup, workspace, execute, *, question=None, choice=None):
    from app.services.file_fields import identifier_evidence
    name, task = lookup
    sources = {}
    try:
        async for event in _read(lookup, workspace, execute, sources, 0):
            yield event
        content = sources.pop(name)
        digest = hashlib.sha256(content.encode("utf8")).hexdigest()
        if choice:
            field, previous, value = choice
            if previous != digest:
                raise FieldVerificationError("The table changed since I asked. Please repeat the lookup.")
            # Recompute the choices locally. Only a unique category may ignore capitalization.
            try:
                identifier_evidence(task, name, content)
            except RecordChoice as pending:
                literal = pending.options.get(value.casefold()) if field == pending.field else None
                if literal is None:
                    raise FieldVerificationError("That choice didn't match. Please repeat the lookup with the exact value.")
            else:
                raise FieldVerificationError("Please repeat the original lookup.")
            task = task.removesuffix(".") + f' and {field} is "{literal}".'
        evidence = identifier_evidence(task, name, content)
        if not evidence:
            raise FieldVerificationError("Please specify the identifier and the exact matching fields.")
        # A single literal value already proved by an exact match requires no inference.
        answer = f"**{evidence[0]}**\n\nSource: {name}"
    except RecordChoice as exc:
        from app.agent.lookup_reply import receipt
        marker = receipt(workspace, question) if question and not choice else None
        if marker:
            yield {**marker, "record_field": exc.field, "record_digest": digest}
            answer = f"Multiple records match. Which {exc.field} should I use?"
        else:
            answer = f"Multiple records match. Repeat the question with the {exc.field}."
    except FieldVerificationError as exc:
        answer = str(exc)
        if answer.startswith("Multiple records"):
            answer += ". Repeat the question with another column and its exact value to narrow it down."
    except OSError:
        answer = "I couldn't access the selected workspace."
    yield {"type": "content", "content": answer}
    yield {"type": "done"}
