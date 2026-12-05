#!/usr/bin/env python3
"""Live eval runner for the market-data sources (Tauric, Alpaca, FMP).

Subcommands: e1, e4, e4-score, e5, snapshot, e2-score.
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
    "e1": "daily bars: Tauric and Alpaca vs a reference (yfinance or FMP)",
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
        else e1_prices.universe_health_care(exclude=cfg.get("exclude"))
    )
    budget = CallBudget(args.max_calls)
    result = e1_prices.run_e1(build_sources(budget), symbols, cfg, budget)
    json_path, md_path = write_report("e1", result, e1_prices.EXPLANATIONS, out_dir=args.out_dir)
    print(f"report: {md_path}")
    print(f"json: {json_path}")
    return 0


def _run_e4(args: argparse.Namespace) -> int:
    from scripts.evals import e4_coverage
    from scripts.evals._report import write_report
    from scripts.evals._sources import CallBudget, build_sources, load_config, sp500_constituents

    config = load_config()
    cfg = dict(config["e4"])
    sample = args.sample or cfg["analyst_sample"]
    analyst_symbols = e4_coverage.analyst_sample(sp500_constituents(), sample, cfg["seed"])
    earnings_symbols = list(config["e2"]["symbols"])
    budget = CallBudget(args.max_calls)
    result = e4_coverage.run_e4(
        build_sources(budget), earnings_symbols, analyst_symbols, cfg, budget
    )
    json_path, md_path = write_report("e4", result, e4_coverage.EXPLANATIONS, out_dir=args.out_dir)
    print(f"report: {md_path}")
    print(f"json: {json_path}")
    return 0


def _run_e4_score(args: argparse.Namespace) -> int:
    import json
    from datetime import date, timedelta

    from scripts.evals import e4_coverage
    from scripts.evals._report import write_report
    from scripts.evals._sources import CallBudget, build_sources, load_config

    paths = e4_coverage.load_reports(args.reports)
    if not paths:
        print(f"e4-score: no reports match {args.reports}", file=sys.stderr)
        return 1
    today = date.today().isoformat()
    dates = []
    for path in paths:
        with open(path, encoding="utf-8") as fh:
            for by_source in (json.load(fh).get("predictions") or {}).values():
                dates += [d for d in (by_source or {}).values() if d and d < today]
    if not dates:
        print("e4-score: no predicted date has passed yet", file=sys.stderr)
        return 1
    budget = CallBudget(args.max_calls)
    sources = build_sources(budget)
    if sources.fmp is None:
        print("e4-score: FMP is not configured (needs FMP_API_KEY)", file=sys.stderr)
        return 2
    lo = (date.fromisoformat(min(dates)) - timedelta(days=1)).isoformat()
    hi = (date.fromisoformat(max(dates)) + timedelta(days=1)).isoformat()
    notes: list[str] = []
    try:
        actuals = e4_coverage.fetch_actuals(sources.fmp, lo, hi)
    except Exception as exc:  # noqa: BLE001 - report what we could not fetch
        print(
            f"e4-score: could not fetch actual report dates: {type(exc).__name__}", file=sys.stderr
        )
        return 1
    e4_cfg = load_config()["e4"]
    result = e4_coverage.score_e4(
        paths,
        actuals,
        today=today,
        threshold=e4_cfg["thresholds"]["earnings_correct"],
        min_scored=e4_cfg.get("min_scored", e4_coverage.DEFAULT_MIN_SCORED),
    )
    result["notes"] = notes
    result["sources_used"] = ["fmp"]
    result["budget"] = f"{budget.used} of {budget.max_calls} calls"
    json_path, md_path = write_report(
        "e4score", result, e4_coverage.EXPLANATIONS, out_dir=args.out_dir
    )
    print(f"report: {md_path}")
    print(f"json: {json_path}")
    return 0


def _run_e5(args: argparse.Namespace) -> int:
    from pathlib import Path

    from scripts.evals import e5_news
    from scripts.evals._report import write_report
    from scripts.evals._sources import CallBudget, build_sources, load_config

    cfg = dict(load_config()["e5"])
    tickers = {str(k): list(v or []) for k, v in cfg["tickers"].items()}
    budget = CallBudget(args.max_calls)
    result = e5_news.run_e5(build_sources(budget), tickers, cfg, budget)
    json_path, md_path = write_report("e5", result, e5_news.EXPLANATIONS, out_dir=args.out_dir)
    sheet = Path(md_path).with_name(Path(md_path).name.replace("_e5_", "_e5_judge_"))
    sheet.write_text(
        e5_news.judge_sheet(result["results"], cfg["judge_sample_share"], cfg["seed"]),
        encoding="utf-8",
    )
    print(f"report: {md_path}")
    print(f"json: {json_path}")
    print(f"judging sheet: {sheet}")
    return 0


def _run_snapshot(args: argparse.Namespace) -> int:
    from datetime import datetime, timezone

    from scripts.evals import snapshots
    from scripts.evals._sources import CallBudget, build_sources, load_config

    cfg = load_config()["e2"]
    budget = CallBudget(args.max_calls)
    sources = build_sources(budget)
    result = snapshots.run_snapshot(
        sources, args.what, cfg, args.out_dir, datetime.now(timezone.utc), budget
    )
    for kind, path in result["paths"].items():
        print(f"{kind}: {result['counts'][kind]} lines -> {path}")
    for note in result["notes"] + sources.notes:
        print(f"note: {note}", file=sys.stderr)
    print(f"budget: {budget.used} of {budget.max_calls} calls")
    wanted = ("quotes", "odds") if args.what == "all" else (args.what,)
    empty = [k for k in wanted if not result["usable"].get(k)]
    for kind in empty:
        what = "no trade price" if kind == "quotes" else "no odds line"
        print(f"error: {kind} snapshot is empty ({what} captured)", file=sys.stderr)
    return 1 if empty else 0


def _run_e2_score(args: argparse.Namespace) -> int:
    from scripts.evals import snapshots
    from scripts.evals._report import write_report
    from scripts.evals._sources import load_config

    paths = snapshots.expand_glob(args.glob)
    if not paths:
        print(f"e2-score: no snapshot files match {args.glob}", file=sys.stderr)
        return 1
    cfg = load_config()["e2"]
    result = snapshots.score_e2(paths, cfg["stale_after_seconds"], list(cfg["symbols"]))
    result["sources_used"] = ["snapshots"]
    json_path, md_path = write_report("e2", result, snapshots.EXPLANATIONS, out_dir=args.out_dir)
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
        if name == "e4":
            p.add_argument("--sample", type=int, help="analyst sample size (default from config)")
            p.set_defaults(func=_run_e4)
        if name == "e4-score":
            p.add_argument(
                "--reports",
                default="reports/data_source_eval_e4_*.json",
                help="glob of E4 report JSON files (default reports/data_source_eval_e4_*.json)",
            )
            p.set_defaults(func=_run_e4_score)
        if name == "e5":
            p.set_defaults(func=_run_e5)
        if name == "snapshot":
            p.add_argument(
                "--what", choices=["quotes", "odds", "all"], default="all", help="what to save"
            )
            p.set_defaults(func=_run_snapshot, out_dir="evals-data/snapshots")
        if name == "e2-score":
            p.add_argument(
                "--glob",
                default="evals-data/snapshots/quotes/*.jsonl",
                help="glob of quote snapshot files (default evals-data/snapshots/quotes/*.jsonl)",
            )
            p.set_defaults(func=_run_e2_score)
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
