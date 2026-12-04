#!/usr/bin/env python3
"""Copy scripts/event_odds/event_odds.py into each consumer skill as scripts/_event_odds.py.

The vendored copy embeds config/event-odds/topics.yaml as JSON (packaged skills must not need
PyYAML), by replacing the `_EMBEDDED_TOPICS_JSON = None  # SYNC-TOPICS` line.

Usage:
  python3 scripts/sync_event_odds.py          # write the copies
  python3 scripts/sync_event_odds.py --check  # exit 1 if any copy is stale or missing
"""

from __future__ import annotations

import argparse
import importlib.util
import json
import re
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
SOURCE = REPO_ROOT / "scripts" / "event_odds" / "event_odds.py"
CONSUMERS = REPO_ROOT / "scripts" / "event_odds" / "consumers.txt"
MARKER = "_EMBEDDED_TOPICS_JSON = None  # SYNC-TOPICS\n"
YAML_BLOCK = re.compile(r"# SYNC-YAML-BEGIN.*?# SYNC-YAML-END\n", re.DOTALL)
YAML_STUB = (
    "def _load_yaml_topics(path):\n"
    '    raise RuntimeError("topics.yaml is not shipped with a vendored copy")\n'
)


def _load_source():
    spec = importlib.util.spec_from_file_location("_event_odds_source", SOURCE)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)
    return mod


def consumers() -> list[str]:
    lines = CONSUMERS.read_text(encoding="utf-8").splitlines()
    return [s.strip() for s in lines if s.strip() and not s.lstrip().startswith("#")]


def expected_text() -> str:
    mod = _load_source()
    text = SOURCE.read_text(encoding="utf-8")
    if MARKER not in text:
        raise SystemExit(f"{SOURCE}: embed marker line is missing")
    topics = json.dumps(mod.load_topics(), indent=2, sort_keys=True, ensure_ascii=True)
    if '"""' in topics:
        raise SystemExit("topics JSON must not contain triple quotes")
    embedded = f'_EMBEDDED_TOPICS_JSON = r"""\n{topics}\n"""  # SYNC-TOPICS\n'
    text, swapped = YAML_BLOCK.subn(lambda _m: YAML_STUB, text)
    if swapped != 1:
        raise SystemExit(f"{SOURCE}: expected one SYNC-YAML block, found {swapped}")
    return mod.BANNER + text.replace(MARKER, embedded)


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true")
    args = parser.parse_args(argv)
    expected = expected_text()
    stale = []
    for skill in consumers():
        target = REPO_ROOT / "skills" / skill / "scripts" / "_event_odds.py"
        current = target.read_text(encoding="utf-8") if target.exists() else None
        if current == expected:
            continue
        if args.check:
            stale.append(str(target.relative_to(REPO_ROOT)))
        else:
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(expected, encoding="utf-8", newline="\n")
            print(f"wrote {target.relative_to(REPO_ROOT)}")
    if stale:
        print(
            "stale _event_odds.py copies, run python3 scripts/sync_event_odds.py:",
            *stale,
            sep="\n  ",
        )
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
