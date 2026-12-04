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


def _run_e1(args: argparse.Namespace) -> int:
    from scripts.evals import e1_prices
    from scripts.evals._report import write_report
    from scripts.evals._sources import CallBudget, build_sources, load_config

    cfg = load_config()["e1"]
    days = args.days or cfg["days"]
    cfg = {**cfg, "days": days}
    symbols = (
        [s.strip().upper() for s in args.symbols.split(",") if s.strip()]
        if args.symbols
        else e1_prices.universe_health_care()
    )
    budget = CallBudget(args.max_calls)
    result = e1_prices.run_e1(build_sources(budget), symbols, cfg, budget)
    json_path, md_path = write_report("e1", result, e1_prices.EXPLANATIONS, out_dir=args.out_dir)
    print(f"report: {md_path}")
    print(f"json: {json_path}")
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest="command", required=True)
    for name, help_text in COMMANDS.items():
        p = sub.add_parser(name, help=help_text)
        p.add_argument("--max-calls", type=int, default=600, help="call budget (default 600)")
        p.add_argument("--out-dir", default="reports", help="report directory (default reports)")
        _fx.add_cli_flags(p)
        p.set_defaults(func=_not_implemented)
        if name == "e1":
            p.add_argument("--symbols", help="comma-separated symbols (default: Health Care + SPY)")
            p.add_argument("--days", type=int, help="trading days to compare (default from config)")
            p.set_defaults(func=_run_e1)
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
