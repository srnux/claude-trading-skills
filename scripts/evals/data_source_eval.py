#!/usr/bin/env python3
"""Live eval runner for the market-data sources (Tauric, Alpaca, FMP).

Subcommands are stubs until their tasks land: e1, e4, e4-score, e5, snapshot, e2-score.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO_ROOT))
sys.path.insert(0, str(REPO_ROOT / "skills" / "swing-candidate-metrics" / "scripts"))

import _fx  # noqa: E402

COMMANDS = {
    "e1": "daily bars: Tauric vs FMP/Alpaca close and volume agreement",
    "e4": "analyst, earnings dates and T-bill series sampling",
    "e4-score": "score a completed E4 sample",
    "e5": "news precision by company name vs bare ticker",
    "snapshot": "save a data snapshot for the E2/E11 evals",
    "e2-score": "score the quote-freshness snapshot",
}


def _not_implemented(args: argparse.Namespace) -> int:
    print(f"{args.command}: not implemented yet", file=sys.stderr)
    return 2


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest="command", required=True)
    for name, help_text in COMMANDS.items():
        p = sub.add_parser(name, help=help_text)
        p.add_argument("--max-calls", type=int, default=600, help="call budget (default 600)")
        p.add_argument("--out-dir", default="reports", help="report directory (default reports)")
        _fx.add_cli_flags(p)
        p.set_defaults(func=_not_implemented)
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
