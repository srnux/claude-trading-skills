"""E1: do Tauric and Alpaca daily bars agree with FMP, close for close and volume for volume.

The verdicts decide whether Tauric and Alpaca keep their places in the routing chains.
"""

from __future__ import annotations

import statistics
import sys
from typing import Callable

from scripts.evals._sources import (
    VENDOR_DIR,
    BudgetExhausted,
    CallBudget,
    Sources,
    sp500_constituents,
)

if str(VENDOR_DIR) not in sys.path:
    sys.path.insert(0, str(VENDOR_DIR))

from _tauric_data import TauricError  # noqa: E402

ALPACA_BATCH = 50
STOP_KINDS = {"quota", "rate_limited", "not_configured"}
MIN_SYMBOLS = 10  # default; config e1.min_symbols overrides
SHORT_HISTORY_BELOW = 0.9  # compared rows under this share of FMP rows: short history
EDGE_SLACK = 5  # sessions at either window edge that may be missing without counting
MIN_SESSIONS = 20
NO_ADJ = "not comparable (no FMP adjClose)"

EXPLANATIONS = {
    "tauric_vs_fmp_adj": "Tauric against FMP's dividend-adjusted close; both should adjust alike.",
    "alpaca_vs_fmp": "Alpaca against FMP's plain close (split-adjusted only).",
    "tauric_vs_fmp_adj.close.n": "How many trading days were compared (more is stronger proof).",
    "tauric_vs_fmp_adj.close.median_abs_bp": (
        "Typical price gap in basis points (1 bp = 0.01%); under 2 means near-identical."
    ),
    "tauric_vs_fmp_adj.close.share_over_10bp": (
        "Share of days the gap exceeded 0.10%; under 0.5% of days is acceptable."
    ),
    "tauric_vs_fmp_adj.close.pass_median": "True when the typical gap is small enough.",
    "tauric_vs_fmp_adj.close.pass_tail": "True when big-gap days are rare enough.",
    "tauric_vs_fmp_adj.volume.n": "How many trading days had volume compared.",
    "tauric_vs_fmp_adj.volume.share_within": "Share of days volume was within 5% of FMP's.",
    "tauric_vs_fmp_adj.volume.pass": "True when at least 95% of days agree on volume.",
    "alpaca_vs_fmp.close.n": "How many trading days were compared (more is stronger proof).",
    "alpaca_vs_fmp.close.median_abs_bp": (
        "Typical price gap in basis points (1 bp = 0.01%); under 2 means near-identical."
    ),
    "alpaca_vs_fmp.close.share_over_10bp": (
        "Share of days the gap exceeded 0.10%; under 0.5% of days is acceptable."
    ),
    "alpaca_vs_fmp.close.pass_median": "True when the typical gap is small enough.",
    "alpaca_vs_fmp.close.pass_tail": "True when big-gap days are rare enough.",
    "alpaca_vs_fmp.volume.n": "How many trading days had volume compared.",
    "alpaca_vs_fmp.volume.share_within": "Share of days volume was within 5% of FMP's.",
    "alpaca_vs_fmp.volume.pass": "True when at least 95% of days agree on volume.",
    "missing_share.tauric": "Share of FMP trading days Tauric has no bar for (should be ~0).",
    "missing_share.alpaca": "Share of FMP trading days Alpaca has no bar for (should be ~0).",
    "provisional_excluded": "Tauric sessions still marked provisional; left out of the stats.",
}


def align(a: list[dict], b: list[dict], field: str) -> dict:
    """Pair rows by date (never by position). Rows without the field count as missing."""
    da = {r["date"]: r.get(field) for r in a if r.get(field) is not None}
    db = {r["date"]: r.get(field) for r in b if r.get(field) is not None}
    return {
        "pairs": [(d, da[d], db[d]) for d in sorted(da.keys() & db.keys())],
        "missing_a": sorted(db.keys() - da.keys()),
        "missing_b": sorted(da.keys() - db.keys()),
    }


def bp_diffs(pairs) -> list[float]:
    return [abs(va - vb) / vb * 10000 for _, va, vb in pairs if vb]


def close_stats(diffs: list[float], thresholds: dict) -> dict:
    n = len(diffs)
    if n == 0:
        return {
            "n": 0,
            "median_abs_bp": None,
            "share_over_10bp": None,
            "pass_median": None,
            "pass_tail": None,
        }
    median = statistics.median(diffs)
    share = sum(1 for d in diffs if d > 10) / n
    return {
        "n": n,
        "median_abs_bp": median,
        "share_over_10bp": share,
        "pass_median": median <= thresholds["median_abs_bp"],
        "pass_tail": share <= thresholds["share_over_10bp"],
    }


def volume_stats(pairs, thresholds: dict) -> dict:
    usable = [(va, vb) for _, va, vb in pairs if vb]
    if not usable:
        return {"n": 0, "share_within": None, "pass": None}
    within = sum(1 for va, vb in usable if abs(va - vb) / vb <= thresholds["volume_tolerance"])
    share = within / len(usable)
    return {
        "n": len(usable),
        "share_within": share,
        "pass": share >= thresholds["volume_share_within"],
    }


def universe_health_care(http_get: Callable | None = None) -> list[str]:
    syms = [r["symbol"] for r in sp500_constituents(http_get) if r["sector"] == "Health Care"]
    return syms + ["SPY"]


def _fmp_rows(data) -> list[dict]:
    if isinstance(data, dict):
        return list(data.get("historical") or [])
    return list(data or [])


def _excuse_edges(a: list[dict], b: list[dict]) -> list[dict]:
    """Reference rows (b) minus at most EDGE_SLACK sessions beyond each end of source rows (a).

    The compared source may start a little later or end a little earlier than the reference;
    that much is excused. Everything else the source lacks counts as missing, so a source that
    returns 30 of 252 days shows the gap instead of being trimmed to its own window.
    """
    if not a or not b:
        return b
    lo, hi = min(r["date"] for r in a), max(r["date"] for r in a)
    dates = sorted(r["date"] for r in b)
    older = dates[: sum(1 for d in dates if d < lo)][-EDGE_SLACK:]
    newer = [d for d in dates if d > hi][:EDGE_SLACK]
    excused = set(older) | set(newer)
    return [r for r in b if r["date"] not in excused]


def _is_fmp_reference(raw, rows: list[dict], route_source) -> bool:
    """True only when the answer is stamped as FMP's own and no other route served it.

    The vendored client stamps every "returns" answer and its rows with the source that served
    it (``dataSource``); an answer from Tauric, Alpaca or yfinance must never serve as the FMP
    reference. An unstamped answer cannot be verified, so it does not qualify either.
    """
    if route_source not in (None, "fmp", "cache"):
        return False
    if isinstance(raw, dict) and raw.get("dataSource") != "fmp":
        return False
    return all(r.get("dataSource") == "fmp" for r in rows)


def _long_enough(cmp: dict, thresholds: dict) -> bool:
    """False (short history) only when compared rows are under 90% of the FMP rows.

    Smaller gaps stay compared; each missing FMP date counts toward missing_share, which fails
    the verdict above the missing_share threshold.
    """
    return cmp["n"] > 0 and cmp["n"] >= SHORT_HISTORY_BELOW * cmp["expected"]


def _compare(a: list[dict], b: list[dict], close_field_b: str, thresholds: dict) -> dict:
    b = _excuse_edges(a, b)
    closes = align(a, b, "close") if close_field_b == "close" else _align_close(a, b, close_field_b)
    vols = align(a, b, "volume")
    return {
        "n": len(closes["pairs"]),
        "close_diffs": bp_diffs(closes["pairs"]),
        "volume_pairs": vols["pairs"],
        "missing": len(closes["missing_a"]),
        "expected": len(closes["pairs"]) + len(closes["missing_a"]),
    }


def _align_close(a: list[dict], b: list[dict], field_b: str) -> dict:
    b2 = [{"date": r["date"], "close": r.get(field_b)} for r in b]
    return align(a, b2, "close")


def _symbol_detail(cmp: dict, thresholds: dict) -> dict:
    return {
        "n": cmp["n"],
        **{k: v for k, v in close_stats(cmp["close_diffs"], thresholds).items() if k != "n"},
        "missing": cmp["missing"],
    }


def _aggregate(parts: list[dict], thresholds: dict) -> dict | None:
    if not parts:
        return None
    diffs = [d for p in parts for d in p["close_diffs"]]
    vpairs = [v for p in parts for v in p["volume_pairs"]]
    return {
        "close": close_stats(diffs, thresholds),
        "volume": volume_stats(vpairs, thresholds),
        "_missing": sum(p["missing"] for p in parts),
        "_expected": sum(p["expected"] for p in parts),
    }


def _verdict(
    name, agg, missing_share, thresholds, decides, absent_reason, covered, total, min_symbols
):
    """Pass or fail only on full coverage and enough data; anything less is 'not checked'."""
    if total < min_symbols:
        return {
            "name": name,
            "pass": None,
            "reason": f"smoke run: fewer than {min_symbols} symbols",
            "decides": decides,
        }
    if agg is None or agg["close"]["n"] == 0:
        return {"name": name, "pass": None, "reason": absent_reason, "decides": decides}
    reason = None
    if covered < total:
        reason = f"incomplete coverage: {covered} of {total} symbols compared"
    elif covered < min_symbols or agg["close"]["n"] < MIN_SESSIONS:
        reason = (
            f"too little data: {covered} symbols, {agg['close']['n']} sessions "
            f"(need {min_symbols}+ symbols and {MIN_SESSIONS}+ sessions)"
        )
    if reason:
        return {"name": name, "pass": None, "reason": reason, "decides": decides}
    ok = bool(
        agg["close"]["pass_median"]
        and agg["close"]["pass_tail"]
        and agg["volume"]["pass"]
        and (missing_share is not None and missing_share <= thresholds["missing_share"])
    )
    return {
        "name": name,
        "pass": ok,
        "reason": "all four checks hold"
        if ok
        else "close gap, big-gap days, volume or gaps failed",
        "decides": decides,
    }


def run_e1(sources: Sources, symbols: list[str], cfg: dict, budget: CallBudget) -> dict:
    th = cfg["thresholds"]
    days = cfg["days"]
    min_symbols = cfg.get("min_symbols", MIN_SYMBOLS)
    notes = list(sources.notes)
    tauric, alpaca, fmp = sources.tauric, sources.alpaca, sources.fmp
    not_configured = [n for n, s in (("tauric", tauric), ("alpaca", alpaca), ("fmp", fmp)) if not s]
    per_symbol: dict[str, dict] = {s: {} for s in symbols}
    t_parts: list[dict] = []
    a_parts: list[dict] = []
    t_no_adj = False
    provisional_excluded = 0
    not_checked: list[str] = []
    exhausted = False
    processed: set[str] = set()
    failed: set[str] = set()
    t_covered: set[str] = set()
    a_covered: set[str] = set()
    alpaca_failed = False

    alpaca_rows: dict[str, list[dict]] = {}
    if alpaca is not None and fmp is not None:
        try:
            for i in range(0, len(symbols), ALPACA_BATCH):
                alpaca_rows.update(alpaca.daily_bars(symbols[i : i + ALPACA_BATCH], days) or {})
        except BudgetExhausted:
            exhausted = True
        except Exception as exc:  # noqa: BLE001 - one source failing must not stop the eval
            notes.append(f"alpaca: error {type(exc).__name__}")
            alpaca = None
            alpaca_failed = True

    tauric_live = tauric is not None
    for sym in symbols:
        if exhausted:
            break
        if fmp is None:
            break
        try:
            t_data = None
            if tauric_live:
                try:
                    t_data = tauric.daily_bars(sym, days)
                except TauricError as exc:
                    if exc.kind in STOP_KINDS:
                        tauric_live = False
                        notes.append(f"tauric: {exc.kind}")
                    else:
                        notes.append(f"tauric: {exc.kind} on {sym}")
            f_raw = fmp.get_historical_prices(sym, days, purpose="returns")
            f_rows = _fmp_rows(f_raw)
            f_route = getattr(fmp, "last_route_source", None)
        except BudgetExhausted:
            exhausted = True
            break
        except Exception as exc:  # noqa: BLE001
            notes.append(f"fmp: error {type(exc).__name__} on {sym}")
            not_checked.append(f"{sym} (FMP call failed)")
            failed.add(sym)
            continue
        if not _is_fmp_reference(f_raw, f_rows, f_route):
            notes.append(f"fmp: reference for {sym} was not served by FMP")
            not_checked.append(f"{sym} (FMP reference not from FMP)")
            failed.add(sym)
            continue
        processed.add(sym)
        if t_data:
            prov = set(t_data.get("provisional_dates") or [])
            t_rows = [r for r in t_data.get("rows") or [] if r["date"] not in prov]
            provisional_excluded += sum(1 for r in t_data.get("rows") or [] if r["date"] in prov)
            f_adj_basis = [r for r in f_rows if r["date"] not in prov]
            if any(r.get("adjClose") is None for r in f_adj_basis):
                t_no_adj = True
                per_symbol[sym]["tauric_vs_fmp_adj"] = NO_ADJ
            else:
                cmp = _compare(t_rows, f_adj_basis, "adjClose", th)
                t_parts.append(cmp)
                if _long_enough(cmp, th):
                    t_covered.add(sym)
                else:
                    not_checked.append(f"{sym} (tauric: short history)")
                per_symbol[sym]["tauric_vs_fmp_adj"] = _symbol_detail(cmp, th)
        elif tauric_live:
            notes.append(f"tauric: no bars for {sym}")
            not_checked.append(f"{sym} (tauric: no bars)")
        if alpaca_rows.get(sym):
            cmp = _compare(alpaca_rows[sym], f_rows, "close", th)
            a_parts.append(cmp)
            if _long_enough(cmp, th):
                a_covered.add(sym)
            else:
                not_checked.append(f"{sym} (alpaca: short history)")
            per_symbol[sym]["alpaca_vs_fmp"] = _symbol_detail(cmp, th)
        elif alpaca is not None:
            notes.append(f"alpaca: no bars for {sym}")
            not_checked.append(f"{sym} (alpaca: no bars)")

    if exhausted:
        notes.append("budget: call budget reached")
        not_checked += [
            f"{s} (budget exhausted)" for s in symbols if s not in processed and s not in failed
        ]
    elif fmp is None:
        not_checked += [f"{s} (no FMP reference)" for s in symbols]
    for name in not_configured:
        not_checked.append(f"{name} comparisons (not configured)")
    if tauric is not None and not tauric_live:
        not_checked.append("tauric comparisons for the symbols after the stop (see notes)")

    t_agg = _aggregate(t_parts, th)
    a_agg = _aggregate(a_parts, th)

    def share(agg):
        return None if agg is None or not agg["_expected"] else agg["_missing"] / agg["_expected"]

    t_share, a_share = share(t_agg), share(a_agg)
    metrics: dict = {}
    for key, agg, no_adj in (
        ("tauric_vs_fmp_adj", t_agg, t_no_adj and not t_parts),
        ("alpaca_vs_fmp", a_agg, False),
    ):
        if no_adj:
            metrics[key] = NO_ADJ
        elif agg is None:
            metrics[key] = "not compared"
        else:
            metrics[key] = {"close": agg["close"], "volume": agg["volume"]}
    metrics["missing_share"] = {"tauric": t_share, "alpaca": a_share}
    metrics["provisional_excluded"] = provisional_excluded

    if tauric is None:
        t_reason = "not configured"
    elif metrics["tauric_vs_fmp_adj"] == NO_ADJ:
        t_reason = NO_ADJ
    else:
        t_reason = "no comparable data"
    a_reason = "no comparable data"
    if alpaca_failed:
        a_reason = "alpaca call failed (see notes)"
    elif alpaca is None:
        a_reason = "not configured"
    if fmp is None:
        t_reason = a_reason = "no FMP reference (not configured)"
    verdicts = [
        _verdict(
            "Tauric bars",
            t_agg,
            t_share,
            th,
            "Tauric keeps first place in bars_returns / stays in bars_levels",
            t_reason,
            len(t_covered),
            len(symbols),
            min_symbols,
        ),
        _verdict(
            "Alpaca bars",
            a_agg,
            a_share,
            th,
            "Alpaca keeps first place in bars_levels",
            a_reason,
            len(a_covered),
            len(symbols),
            min_symbols,
        ),
    ]
    return {
        "metrics": metrics,
        "per_symbol": per_symbol,
        "provisional_excluded": provisional_excluded,
        "verdicts": verdicts,
        "not_checked": not_checked,
        "notes": notes,
        "not_configured": not_configured,
        "sources_used": [n for n in ("tauric", "alpaca", "fmp") if n not in not_configured],
        "budget": f"{budget.used} of {budget.max_calls} calls",
    }
