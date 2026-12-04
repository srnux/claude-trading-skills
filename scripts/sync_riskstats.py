#!/usr/bin/env python3
"""Copy the shared risk/indicator modules in scripts/riskstats/ into each consumer skill.

Each (source, vendored name) pair in MODULES is copied to
skills/<consumer>/scripts/<vendored name> for every skill in scripts/riskstats/consumers.txt.

Usage:
  python3 scripts/sync_riskstats.py          # write the copies
  python3 scripts/sync_riskstats.py --check  # exit 1 if any copy is stale or missing
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
SOURCE_DIR = REPO_ROOT / "scripts" / "riskstats"
CONSUMERS = SOURCE_DIR / "consumers.txt"
# (source file in scripts/riskstats/, vendored name in skills/<id>/scripts/)
MODULES = [("riskstats.py", "_riskstats.py"), ("indicators.py", "_indicators.py")]

BANNER = (
    "# VENDORED from scripts/riskstats/{src} by scripts/sync_riskstats.py — do not edit.\n"
    "# Edit the source and re-run: python3 scripts/sync_riskstats.py\n"
)


def consumers() -> list[str]:
    lines = CONSUMERS.read_text(encoding="utf-8").splitlines()
    return [s.strip() for s in lines if s.strip() and not s.lstrip().startswith("#")]


def expected_text(src: str) -> str:
    return BANNER.format(src=src) + (SOURCE_DIR / src).read_text(encoding="utf-8")


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true")
    args = parser.parse_args(argv)
    stale = []
    for src, name in MODULES:
        expected = expected_text(src)
        for skill in consumers():
            target = REPO_ROOT / "skills" / skill / "scripts" / name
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
        print("stale vendored copies, run python3 scripts/sync_riskstats.py:", *stale, sep="\n  ")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
