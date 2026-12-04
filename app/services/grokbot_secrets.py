"""
Codes Bible asks for, kept by Xod (owner directive, 2026-12-03).

WHY THIS EXISTS
X now requires a Chat PIN before messages can be sent to people.
Inside the Grok Bot app, Bible presents a "Secrets" card asking for
that PIN (a field labelled CHAT_PIN under the heading "X Chat PIN",
with a Submit button) and waits. The owner gives Xod a code ONCE;
from then on, whenever a Secrets card naming a code Xod holds pops
up, the Grok Bot watcher (services/grokbot_app.py, Partner side
partner/grokbot_ax.py) fills the field with the stored code and
presses Submit itself, so the queue never stalls on a code again.

THE STORE
Values live ONLY in the macOS Keychain, through this tree's
existing vault (services/secret_store.py over services/keychain.py:
the single "Xod API keys" vault item, account per name below).
There is no file-based fallback for values at rest, and no value is
ever written to a log, a decision record, a status surface, or a
test fixture. Log lines and status carry the secret NAME only —
never the value, never its length, never any of its characters.

Each Grok Bot secret is one vault account:
    grokbot_secret_<name, lowercased>     e.g. grokbot_secret_chat_pin

THE REGISTRY (data-driven)
Which codes exist is DATA, not code paths: a list of entries
{name, labels, app}. A Secrets card matches when its field label
(or its heading) equals the entry's name or any of its labels,
case-insensitively. The built-in defaults below can be extended or
overridden without code changes by a registry.json in
DATA_DIR/grokbot_secrets/ holding a JSON list of the same shape;
entries there replace built-ins with the same name and add new
names. The registry carries names and labels only, never values.

First supported secret: CHAT_PIN (labels "X Chat PIN", "CHAT_PIN"),
the X Chat PIN from the owner's 2026-12-03 screenshot.

ENTRY
The owner enters a code once, inside Xod: POST /api/grokbot/secrets
(registered in services/grokbot_bridge.register_routes, beside the
other Grok Bot routes) with {name, value}; GET on the same route
lists the registry with a stored flag per name (names only). The
watcher's status surface likewise shows stored NAMES only.

Test seams (module-level, the grokbot_approvals pattern):
  _get_fn(name) -> str          the stored value, "" when absent
  _set_fn(name, value) -> None  store (or, on "", delete) a value
The defaults bind secret_store.get / secret_store.save; tests
inject a fake in-memory store holding a dummy value.
"""
import json
import logging
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

logger = logging.getLogger("xod.grokbot_secrets")

# ------------------------------------------------------------------ registry
# Data, not code: {name, labels, app}. Add a code by adding an
# entry here or in DATA_DIR/grokbot_secrets/registry.json.
DEFAULT_REGISTRY: List[Dict[str, Any]] = [
    {"name": "CHAT_PIN", "labels": ["X Chat PIN", "CHAT_PIN"], "app": "X"},
]

ACCOUNT_PREFIX = "grokbot_secret_"

# Test seams (see module docstring).
_get_fn: Optional[Callable[[str], str]] = None
_set_fn: Optional[Callable[[str, str], None]] = None


def _registry_path() -> Path:
    from app.paths import DATA_DIR
    return DATA_DIR / "grokbot_secrets" / "registry.json"


def registry() -> List[Dict[str, Any]]:
    """The secret registry: the built-in defaults merged with any
    entries in DATA_DIR/grokbot_secrets/registry.json (same name
    replaces, new names add). A malformed file is ignored with a
    warning — a bad registry file must never take the watcher
    down, and it can never invent a value."""
    out: Dict[str, Dict[str, Any]] = {}
    for e in DEFAULT_REGISTRY:
        out[e["name"].upper()] = {"name": e["name"],
                                  "labels": list(e.get("labels") or []),
                                  "app": e.get("app") or ""}
    try:
        extra = json.loads(_registry_path().read_text())
        if isinstance(extra, list):
            for e in extra:
                if not isinstance(e, dict) or not e.get("name"):
                    continue
                name = str(e["name"]).strip()
                labels = [str(x) for x in (e.get("labels") or [])
                          if str(x).strip()]
                if name.upper() not in [x.upper() for x in labels]:
                    labels.append(name)
                out[name.upper()] = {"name": name, "labels": labels,
                                     "app": str(e.get("app") or "")}
    except FileNotFoundError:
        pass
    except Exception as e:
        logger.warning(f"grokbot secrets registry unreadable, defaults only: {e}")
    return list(out.values())


def match_secret(label: str) -> Optional[Dict[str, Any]]:
    """The registry entry a card's field label or heading names,
    or None: the name itself and every label match, case-insensitively.
    An unmatched label is an unknown secret — the watcher leaves
    that card untouched and logs it as awaiting the owner."""
    want = str(label or "").strip().casefold()
    if not want:
        return None
    for e in registry():
        names = [e["name"]] + list(e.get("labels") or [])
        if any(want == str(n).strip().casefold() for n in names):
            return e
    return None


def known_name(name: str) -> Optional[Dict[str, Any]]:
    """The registry entry for an exact secret name, or None."""
    want = str(name or "").strip().upper()
    for e in registry():
        if e["name"].upper() == want:
            return e
    return None


# ------------------------------------------------------------------ the store
def _account(name: str) -> str:
    return ACCOUNT_PREFIX + str(name).strip().lower()


def get_value(name: str) -> str:
    """The stored value for a registry name, "" when none is
    stored (or the vault cannot be read). Callers must treat ""
    as 'awaiting the owner', never as a value to type."""
    if _get_fn is not None:
        return _get_fn(name) or ""
    from app.services import secret_store
    return secret_store.get(_account(name)) or ""


def set_value(name: str, value: str) -> None:
    """Store a code the owner entered (an empty value deletes it).
    Raises ValueError for a name the registry does not know: Xod
    never stores a code it would not know how to use."""
    if known_name(name) is None:
        raise ValueError(f"unknown grokbot secret '{name}'")
    if _set_fn is not None:
        _set_fn(name, value)
        return
    from app.services import secret_store
    secret_store.save(_account(name), value)


def has_value(name: str) -> bool:
    return bool(get_value(name))


def stored_names() -> List[str]:
    """Registry names that currently hold a value. NAMES ONLY —
    this is the only secret-shaped thing a status surface may show."""
    return [e["name"] for e in registry() if has_value(e["name"])]


def describe() -> List[Dict[str, Any]]:
    """The entry/status surface: every registry entry with its
    labels, app, and whether a value is stored. No values, no
    lengths, no characters of any value."""
    return [{"name": e["name"], "labels": list(e.get("labels") or []),
             "app": e.get("app") or "", "stored": has_value(e["name"])}
            for e in registry()]
