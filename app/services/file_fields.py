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


def _conditions(text):
    """Only equality joined by AND. Preserve literal case, punctuation and leading zeros."""
    conditions = {}
    clause = re.compile(
        r'([\w -]{1,64}?)(?:\s*[:=]\s*|\s+is\s+)'
        r'(?:"([^"\r\n]{1,128})"|\'([^\'\r\n]{1,128})\'|([\w./-]{1,128}))'
        r'(?:\s+and\s+(?=\S)|$)', re.I)
    while text:
        match = clause.match(text)
        if not match or len(conditions) == 6:
            raise FieldVerificationError("Expected a field and an exact value for each lookup condition")
        key = _key(match[1])
        value = next(v for v in match.groups()[1:] if v is not None)
        if not key or key in conditions or not value.strip():
            raise FieldVerificationError("Lookup conditions must name distinct fields with nonempty values")
        conditions[key] = value
        text = text[match.end():]
    return conditions


CHOICE_FIELDS = ("region", "department", "team", "site", "location", "branch", "warehouse",
                 "country", "city", "category", "status", "year", "quarter", "version", "environment")


class RecordChoice(FieldVerificationError):
    """One non-identifier column can distinguish every matching row."""
    def __init__(self, field, values):
        super().__init__("Multiple records match the requested conditions")
        self.field = field
        self.options = {str(v).casefold(): str(v) for v in values}


def _one_record(rows, conditions, target):
    selected = []
    for pairs in rows:
        fields = {}
        for label, value in pairs:
            key = _key(label)
            if key in fields or not key:
                raise FieldVerificationError("Duplicate or empty record field")
            fields[key] = value
        if any(type(fields.get(k)) not in (int, str) for k in conditions):
            raise FieldVerificationError("A lookup field is missing or is not a scalar")
        if all(str(fields[k]) == v for k, v in conditions.items()):
            selected.append(fields)
    if not selected:
        raise FieldVerificationError("No record matches the requested conditions")
    if len(selected) > 1:
        for key in CHOICE_FIELDS:
            values = [row.get(key) for row in selected]
            if (key != target and key not in conditions and len(conditions) < 6
                    and all(type(v) in (str, int) and re.fullmatch(r"[\w-]+(?: [\w-]+){0,3}", str(v))
                            and len(str(v)) <= 64 for v in values)
                    and len({str(v).casefold() for v in values}) == len(values)):
                raise RecordChoice(key, values)
        raise FieldVerificationError("Multiple records match the requested conditions")
    return [(target, selected[0].get(target))]


def _pairs(content, suffix, conditions, target):
    if suffix == ".json":
        root = json.loads(content, object_pairs_hook=_Object)
        if conditions:
            rows = [root] if isinstance(root, _Object) else root
            if not isinstance(rows, list) or not all(isinstance(row, _Object) for row in rows):
                raise FieldVerificationError("Expected JSON records")
            return _one_record(rows, conditions, target)
        if not isinstance(root, _Object):
            raise FieldVerificationError("expected a single JSON record")
        return root
    if suffix in (".tsv", ".csv"):
        rows = [row for row in csv.reader(io.StringIO(content), strict=True,
                                          delimiter="\t" if suffix == ".tsv" else ",") if row]
        if conditions:
            if len(rows) < 2 or any(len(row) != len(rows[0]) for row in rows[1:]):
                raise FieldVerificationError("Incomplete or malformed table")
            return _one_record((zip(rows[0], row) for row in rows[1:]), conditions, target)
        if len(rows) != 2 or len(rows[0]) != len(rows[1]):
            raise FieldVerificationError("expected a header and one complete record")
        return list(zip(*rows))
    if conditions:
        raise FieldVerificationError("Record lookups require a JSON, CSV or TSV file")
    pairs = []
    for line in content.splitlines():
        line = re.sub(r"^[-*+]\s+", "", line.strip())
        if suffix == ".md":
            line = re.sub(r"^\*\*([\w -]{1,80}[:=]?)\*\*", r"\1", line)
        match = re.fullmatch(r"([\w -]{1,80})\s*[:=]\s*(.*)", line)
        if match:
            pairs.append(match.groups())
    return pairs


def identifier_evidence(task, path, content):
    """Return the verified value and a minimal projection, or None outside this grammar."""
    match = re.fullmatch(
        r'(?:read|inspect|review)\s+["\']?' + re.escape(path) +
        r'["\']?,?\s+(?:and\s+)?(?:return|extract|report|give me|find)\s+'
        r'(?:only\s+)?(?:the\s+)?(?:exact\s+)?'
        r'((?:[^\W_]{1,32}[ _-]){0,5}(?:id|identifier|code|number|reference|sku))'
        r'(?:\s+(?:where|for)\s+(.+?))?\.?',
        task.strip(), re.I)
    if not match or re.search(r"\b(?:and|or|not|without|except)\b", match[1], re.I):
        return None
    key = _key(match[1])
    condition = match[2] or ""
    # "for invoice ID INV-0037" has no operator. Only infer equality for
    # one explicit label followed by a single number-bearing reference.
    implicit = re.fullmatch(r"([\w -]{1,64}?)\s+([\w./-]{1,128})", condition)
    if (implicit and re.search(r"\d", implicit[2]) and
            not re.search(r"\b(?:is|and|or|not|except|before|after|over|under)\b", implicit[1], re.I)):
        condition = f"{implicit[1]}={implicit[2]}"
    conditions = _conditions(condition)
    try:
        pairs = _pairs(content.lstrip("\ufeff"), Path(path).suffix.lower(), conditions, key)
    except FieldVerificationError:
        raise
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
    value = values.pop()
    return value, {key: value}


def requested_identifier(task, path, content):
    evidence = identifier_evidence(task, path, content)
    return evidence[0] if evidence else None
