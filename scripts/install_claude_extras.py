#!/usr/bin/env python3
"""Install the repo's slash commands and agents where Claude Code loads them.

The workflow slash commands (/regime, /swing, /close-trade ...) live in ``commands/`` and
the research agents (swing-quant, swing-risk ...) in ``agents/``. Claude Code reads them
only from ``.claude/commands/`` and ``.claude/agents/``, which are git-ignored, so a fresh
checkout has neither: ``/swing --deep`` cannot start its agents by name.

This copies every ``*.md`` file across. A copy that already matches (line endings
ignored) is left alone; a copy that differs (you edited it, or the repo version is newer)
is kept and reported unless ``--force`` is given. Nothing else in ``.claude/`` is touched.
Restart Claude Code afterwards: it loads commands and agents at start.

    python3 scripts/install_claude_extras.py           # install or report
    python3 scripts/install_claude_extras.py --check   # report only; exit 1 if incomplete
    python3 scripts/install_claude_extras.py --force   # also replace copies that differ
"""

from __future__ import annotations

import argparse
import shutil
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
KINDS = ("commands", "agents")


def _text(path: Path) -> bytes:
    return path.read_bytes().replace(b"\r\n", b"\n")


def status(root: Path = ROOT) -> list[dict]:
    """One entry per shipped file: kind, name, source, target, state.

    state is missing, up_to_date or differs.
    """
    items = []
    for kind in KINDS:
        source_dir = root / kind
        if not source_dir.is_dir():
            continue
        for source in sorted(source_dir.glob("*.md")):
            target = root / ".claude" / kind / source.name
            if not target.exists():
                state = "missing"
            elif _text(target) == _text(source):
                state = "up_to_date"
            else:
                state = "differs"
            items.append(
                {
                    "kind": kind,
                    "name": source.name,
                    "source": source,
                    "target": target,
                    "state": state,
                }
            )
    return items


def install(root: Path = ROOT, force: bool = False) -> list[dict]:
    """Copy missing files (and differing ones with ``force``); state becomes installed,
    replaced, up_to_date or differs (kept)."""
    items = status(root)
    for item in items:
        if item["state"] == "missing" or (force and item["state"] == "differs"):
            item["target"].parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(item["source"], item["target"])
            item["state"] = "installed" if item["state"] == "missing" else "replaced"
    return items


_LABELS = {
    "missing": "missing",
    "up_to_date": "up to date",
    "differs": "differs (your copy kept; --force replaces it)",
    "installed": "installed",
    "replaced": "replaced",
}


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--root", type=Path, default=ROOT, help="repository root")
    parser.add_argument("--check", action="store_true", help="report only, write nothing")
    parser.add_argument("--force", action="store_true", help="replace copies that differ")
    args = parser.parse_args(argv)
    items = status(args.root) if args.check else install(args.root, force=args.force)
    for item in items:
        print(f"{item['kind']}/{item['name']}: {_LABELS[item['state']]}")
    if args.check:
        incomplete = [i for i in items if i["state"] != "up_to_date"]
        if incomplete:
            print(f"{len(incomplete)} not installed or out of date: run without --check.")
        return 1 if incomplete else 0
    if any(i["state"] in ("installed", "replaced") for i in items):
        print("Done: restart Claude Code so it loads the new commands and agents.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
