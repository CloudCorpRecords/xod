#!/usr/bin/env python3
"""Social post content gate (built 2026-11-25, owner order).

Scans outbound social post text for the owner's private life: health care
(Planned Parenthood, screenings, medications), sexuality and sex life,
and personal-life details. Exit 0 = PASS, exit 2 = BLOCK (final for that
post; only the owner, in the current conversation, can lift it).

Usage:
  postcheck.py "post text here"
  postcheck.py --file draft.txt
  cat draft.txt | postcheck.py
"""
import json
import re
import sys
from pathlib import Path

PATTERNS_FILE = Path(__file__).with_name("post-patterns.json")


def load_categories():
    data = json.loads(PATTERNS_FILE.read_text())
    compiled = {}
    for category, patterns in data["categories"].items():
        compiled[category] = [re.compile(p, re.IGNORECASE) for p in patterns]
    return compiled


def check(text):
    hits = []
    for category, regexes in load_categories().items():
        for rx in regexes:
            m = rx.search(text)
            if m:
                hits.append((category, m.group(0)))
    return hits


def main(argv):
    if len(argv) > 1 and argv[1] == "--file":
        text = Path(argv[2]).read_text()
    elif len(argv) > 1:
        text = " ".join(argv[1:])
    else:
        text = sys.stdin.read()
    if not text.strip():
        print("BLOCK: empty post text (nothing to verify)")
        return 2
    hits = check(text)
    if hits:
        for category, matched in hits:
            print(f"BLOCK [{category}]: matched \"{matched}\"")
        print("BLOCK: post touches the owner's private life. Do not post. Only the owner, in the current conversation, can lift this.")
        return 2
    print("PASS: no private-life content detected")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
