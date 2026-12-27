"""Validate a single, explicitly requested identifier against a small complete file."""
import csv
import io
import json
import re
from pathlib import Path


class FieldVerificationError(ValueError):
    """No unique, verifiable value for the requested field."""


def _key(label):
    return re.sub(r"[\s_-]+", " ", label.strip()).casefold()


class _Object(list):
    """Retain duplicate JSON keys so contradictory records cannot silently win."""


def _pairs(content, suffix):
    if suffix == ".json":
        root = json.loads(content, object_pairs_hook=_Object)
        if not isinstance(root, _Object):
            raise FieldVerificationError("expected a single JSON record")
        return root
    if suffix in (".tsv", ".csv"):
        rows = [row for row in csv.reader(io.StringIO(content), strict=True,
                                          delimiter="\t" if suffix == ".tsv" else ",") if row]
        if len(rows) != 2 or len(rows[0]) != len(rows[1]):
            raise FieldVerificationError("expected a header and one complete record")
        return list(zip(*rows))
    pairs = []
    for line in content.splitlines():
        line = re.sub(r"^[-*+]\s+", "", line.strip())
        if suffix == ".md":
            line = re.sub(r"^\*\*([\w -]{1,80}[:=]?)\*\*", r"\1", line)
        match = re.fullmatch(r"([\w -]{1,80})\s*[:=]\s*(.*)", line)
        if match:
            pairs.append(match.groups())
    return pairs


def requested_identifier(task, path, content):
    """Return a unique source value, None outside this grammar, or fail on ambiguity."""
    match = re.fullmatch(
        r'(?:read|inspect|review)\s+["\']?' + re.escape(path) +
        r'["\']?,?\s+(?:and\s+)?(?:return|extract|report|give me|find)\s+'
        r'(?:only\s+)?(?:the\s+)?(?:exact\s+)?'
        r'((?:[^\W_]{1,32}[ _-]){0,5}(?:id|identifier|code|number|reference|sku))\.?',
        task.strip(), re.I)
    if not match or re.search(r"\b(?:and|or|not|without|except)\b", match[1], re.I):
        return None
    key = _key(match[1])
    try:
        pairs = _pairs(content.lstrip("\ufeff"), Path(path).suffix.lower())
    except (ValueError, csv.Error, RecursionError) as exc:
        raise FieldVerificationError("Cannot verify the requested identifier in this record") from exc
    if not pairs and Path(path).suffix.lower() not in (".json", ".tsv", ".csv"):
        return None
    values = set()
    for label, value in pairs:
        if _key(label) != key:
            continue
        if type(value) not in (int, str):
            raise FieldVerificationError("Expected one identifier")
        token = str(value).strip()
        if not re.fullmatch(r"[\w][\w./-]{0,127}", token) or token.casefold() in {"null", "none", "n/a", "unknown"}:
            raise FieldVerificationError("Missing or unsupported identifier")
        values.add(token)
    if len(values) != 1:
        raise FieldVerificationError("Requested identifier is absent or conflicting")
    return values.pop()
