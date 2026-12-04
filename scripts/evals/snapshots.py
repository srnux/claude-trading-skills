"""Snapshot mode: save quote (E2) and prediction-market odds (E11) lines for later scoring.

``quote_snapshot`` puts the same symbols side by side from three places: Alpaca's latest trade
(the reference price), the raw Tauric quote (with its own price time and stale flag) and the
Alpaca route price. Lines are appended to ``<out_dir>/<kind>/<YYYY-MM-DD>.jsonl``.
``score_e2`` reads many such files and decides whether Tauric stays first in ``quotes``.
"""

from __future__ import annotations

import glob
import json
import statistics
import sys
from datetime import datetime, time, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

from scripts.evals._sources import BudgetExhausted, CallBudget, Sources

NY = ZoneInfo("America/New_York")
OPEN = time(9, 30)
CLOSE = time(16, 0)
HOLIDAY_TRADE_AGE = timedelta(hours=12)
TAURIC_BATCH = 50
MIN_SESSIONS = 5
STALE_CORRECT_MIN = 0.99
TAURIC_COVERAGE_MIN = 0.99
MAX_UNSCORABLE_SHARE = 0.01
SNAPSHOT_VERSION = 1

NAME_E2 = "Tauric stays first in quotes"
DECIDES_E2 = "Tauric keeps its first place in the quotes routing chain"

EXPLANATIONS = {
    "tauric_median_err_bp": "Typical gap between Tauric's price and the latest trade, in bp "
    "(1 bp = 0.01%); smaller is better.",
    "alpaca_route_median_err_bp": "The same gap for the price the Alpaca route gives (bp).",
    "stale_correct_share": "Share of regular-session lines where Tauric's stale flag matched "
    "what the trade times show (a missing Tauric quote counts as wrong); 99% or more is needed.",
    "tauric_coverage_share": "Share of regular-session lines with a trade price where Tauric "
    "returned a usable quote (price, time and stale flag); 99% or more is needed.",
    "unscorable_share": "Share of regular-session lines with no trade price to compare against.",
    "mcap_present_share": "Share of Tauric quotes that carry a market cap (information only).",
    "n_lines": "How many snapshot lines were read in total.",
    "n_sessions": "How many different regular trading days had snapshot lines.",
    "n_complete_sessions": "Days where every configured symbol had a usable line (these count).",
    "n_scored_lines": "Regular-session lines with every price present, used for the scores.",
}


# ---- clock ---------------------------------------------------------------------------------


def session_state(now_utc: datetime) -> str:
    """'regular' on weekdays 09:30-16:00 New York time, else 'closed' (holidays: see below)."""
    local = now_utc.astimezone(NY)
    if local.weekday() >= 5:
        return "closed"
    return "regular" if OPEN <= local.time() < CLOSE else "closed"


def _iso(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _parse(text) -> datetime | None:
    if not isinstance(text, str) or not text:
        return None
    try:
        dt = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return None
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


# ---- capture -------------------------------------------------------------------------------


def _raw_tauric_quotes(sources: Sources, symbols: list[str]) -> tuple[dict[str, dict], str | None]:
    """Raw Tauric quote items keyed by symbol, plus a note when a batch failed."""
    out: dict[str, dict] = {}
    note = None
    for i in range(0, len(symbols), TAURIC_BATCH):
        batch = symbols[i : i + TAURIC_BATCH]
        body = {"instruments": [f"security:{s}" for s in batch]}
        try:
            # eval-only private call: the public quotes() drops price_time and the stale flag.
            answer = sources.tauric._call("POST", "/v1/quotes", body=body)
        except BudgetExhausted:
            raise
        except Exception as exc:  # noqa: BLE001 - one failed batch must not lose the snapshot
            note = f"tauric quotes failed ({type(exc).__name__})"
            continue
        for item in (answer or {}).get("data") or []:
            key = ((item.get("instrument") or {}).get("key") or "").removeprefix("security:")
            if key:
                out[key] = item
    return out, note


def quote_snapshot(
    sources: Sources, symbols: list[str], now_utc: datetime, budget: CallBudget
) -> list[dict]:
    """One line per symbol: latest trade, raw Tauric quote and Alpaca-route price side by side."""
    trades: dict[str, dict] = {}
    notes: list[str] = []
    if sources.latest_trades is None:
        notes.append("latest trades not configured")
    else:
        try:
            trades = sources.latest_trades(symbols) or {}
        except BudgetExhausted:
            raise
        except Exception as exc:  # noqa: BLE001 - lines are still written, trade fields stay empty
            trades = {}
            notes.append(f"latest trades failed ({type(exc).__name__})")
    tauric: dict[str, dict] = {}
    if sources.tauric is not None:
        tauric, tauric_note = _raw_tauric_quotes(sources, symbols)
        if tauric_note:
            notes.append(tauric_note)
    for note in notes:
        print(f"warning: {note}", file=sys.stderr)
    route: dict[str, dict] = {}
    if sources.alpaca is not None:
        try:
            route = sources.alpaca.quotes(symbols) or {}
        except BudgetExhausted:
            raise
        except Exception:  # noqa: BLE001
            route = {}

    session = session_state(now_utc)
    times = [t for t in (_parse(v.get("time")) for v in trades.values()) if t]
    if session == "regular" and times and now_utc - max(times) > HOLIDAY_TRADE_AGE:
        session = "closed"  # market holiday: the newest trade is from a previous day

    lines = []
    for sym in symbols:
        t = trades.get(sym) or {}
        q = tauric.get(sym) or {}
        line = {
            "v": SNAPSHOT_VERSION,
            "ts": _iso(now_utc),
            "session": session,
            "symbol": sym,
            "trade_price": t.get("price"),
            "trade_time": t.get("time"),
            "tauric_price": q.get("price"),
            "tauric_time": q.get("price_time"),
            "tauric_stale": q.get("stale"),
            "tauric_age_s": q.get("price_age_seconds"),
            "tauric_has_mcap": (q.get("market_cap") is not None) if q else None,
            "alpaca_route_price": (route.get(sym) or {}).get("price"),
        }
        if notes:
            line["note"] = "; ".join(notes)
        lines.append(line)
    return lines


def odds_snapshot(event_odds, now_utc: datetime, budget: CallBudget) -> list[dict]:
    """One line per outcome of each market per topic; a topic with unavailable sources adds a marker line."""
    cfg = event_odds.load_topics()
    ts = _iso(now_utc)
    lines: list[dict] = []
    for topic in sorted(cfg["topics"]):
        budget.spend(1)  # approximate: one unit per topic, however many requests it makes
        got = event_odds.fetch_topic(topic, now_utc, cfg)
        for item in got.get("odds") or []:
            # the identity fetch_topic dedupes on is (url, question): a url alone is shared by
            # every strike of an event (Polymarket slug, Kalshi series)
            market_key = "|".join(str(item.get(k) or "") for k in ("source", "url", "question"))
            for outcome in item.get("outcomes") or []:
                lines.append(
                    {
                        "v": SNAPSHOT_VERSION,
                        "ts": ts,
                        "fetched_at": item.get("fetched_at"),
                        "topic": topic,
                        "source": item.get("source"),
                        "market_key": market_key,
                        "question": item.get("question"),
                        "rules": item.get("rules"),
                        "outcome": outcome.get("name"),
                        "price": outcome.get("price"),
                        "volume_usd": item.get("volume_usd"),
                        "close_time": item.get("end_date"),
                        "illiquid": item.get("illiquid"),
                        "url": item.get("url"),
                    }
                )
        for source in got.get("unavailable") or []:
            note = "; ".join(n for n in got.get("notes") or [] if source in n) or "unavailable"
            lines.append(
                {
                    "v": SNAPSHOT_VERSION,
                    "ts": ts,
                    "topic": topic,
                    "source": source,
                    "unavailable": True,
                    "note": note,
                }
            )
    return lines


def append_jsonl(lines: list[dict], out_dir: str, kind: str, now_utc: datetime) -> str:
    path = Path(out_dir) / kind / f"{now_utc.astimezone(timezone.utc).date().isoformat()}.jsonl"
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "a", encoding="utf-8") as fh:
        for line in lines:
            fh.write(json.dumps(line, default=str) + "\n")
    return str(path)


def run_snapshot(
    sources: Sources, what: str, cfg: dict, out_dir: str, now_utc: datetime, budget: CallBudget
) -> dict:
    """Capture ``what`` (quotes, odds or all); returns counts per kind and any stop reason."""
    if what not in ("quotes", "odds", "all"):
        raise ValueError(f"unknown snapshot kind: {what}")
    result: dict = {"counts": {}, "paths": {}, "notes": [], "usable": {}}
    if what in ("quotes", "all"):
        try:
            lines = quote_snapshot(sources, list(cfg["symbols"]), now_utc, budget)
            result["paths"]["quotes"] = append_jsonl(lines, out_dir, "quotes", now_utc)
            result["counts"]["quotes"] = len(lines)
            result["usable"]["quotes"] = sum(
                1 for ln in lines if _num(ln.get("trade_price")) is not None
            )
        except BudgetExhausted as exc:
            result["notes"].append(f"quotes not saved: {exc}")
    if what in ("odds", "all"):
        if sources.event_odds is None:
            result["notes"].append("odds not saved: event_odds unavailable")
        else:
            try:
                lines = odds_snapshot(sources.event_odds, now_utc, budget)
                result["paths"]["odds"] = append_jsonl(lines, out_dir, "odds", now_utc)
                result["counts"]["odds"] = len(lines)
                result["usable"]["odds"] = sum(1 for ln in lines if not ln.get("unavailable"))
            except BudgetExhausted as exc:
                result["notes"].append(f"odds not saved: {exc}")
    return result


# ---- E2 scoring ----------------------------------------------------------------------------


def _read_lines(paths: list[str]) -> list[dict]:
    out = []
    for path in paths:
        with open(path, encoding="utf-8") as fh:
            for raw in fh:
                raw = raw.strip()
                if not raw:
                    continue
                try:
                    out.append(json.loads(raw))
                except ValueError:
                    continue
    return out


def expand_glob(pattern: str) -> list[str]:
    return sorted(glob.glob(pattern))


def _num(v) -> float | None:
    return float(v) if isinstance(v, (int, float)) and not isinstance(v, bool) else None


def _ref_ok(line: dict) -> bool:
    """A usable reference: a positive Alpaca trade price with a readable trade time."""
    return (_num(line.get("trade_price")) or 0) > 0 and _parse(line.get("trade_time")) is not None


def _tauric_ok(line: dict) -> bool:
    return (
        _num(line.get("tauric_price")) is not None
        and isinstance(line.get("tauric_stale"), bool)
        and _parse(line.get("tauric_time")) is not None
    )


def _scorable(line: dict) -> bool:
    return _ref_ok(line) and _tauric_ok(line) and _num(line.get("alpaca_route_price")) is not None


def _err_bp(price: float, ref: float) -> float:
    return abs(price - ref) / ref * 1e4


def _session_date(line: dict) -> str | None:
    ts = _parse(line.get("ts"))
    return ts.astimezone(NY).date().isoformat() if ts else None


def score_e2(paths: list[str], stale_after: int, symbols: list[str] | None = None) -> dict:
    """Score the quote snapshots. ``symbols`` are the configured names that must be covered."""
    lines = _read_lines(paths)
    regular = [ln for ln in lines if ln.get("session") == "regular"]
    by_date: dict[str, list[dict]] = {}
    for ln in regular:
        d = _session_date(ln)
        if d:
            by_date.setdefault(d, []).append(ln)
    expected = set(symbols or [])
    complete = {
        d
        for d, rows in by_date.items()
        if expected <= {r.get("symbol") for r in rows if _scorable(r)}
    }
    scored = [ln for d in sorted(complete) for ln in by_date[d] if _scorable(ln)]
    # A line with a trade price but no usable Tauric quote is a Tauric failure, never skipped.
    with_ref = [ln for ln in regular if _ref_ok(ln)]
    tauric_fail = sum(1 for ln in with_ref if not _tauric_ok(ln))
    unscorable_share = (len(regular) - len(with_ref)) / len(regular) if regular else None
    tauric_cov = (len(with_ref) - tauric_fail) / len(with_ref) if with_ref else None
    alpaca_missing = sum(
        1 for ln in with_ref if _tauric_ok(ln) and _num(ln.get("alpaca_route_price")) is None
    )
    usable_ref = [ln for d in sorted(complete) for ln in by_date[d] if _ref_ok(ln)]

    metrics: dict = {
        "n_lines": len(lines),
        "n_sessions": len(by_date),
        "n_complete_sessions": len(complete),
        "n_scored_lines": len(scored),
        "tauric_median_err_bp": None,
        "alpaca_route_median_err_bp": None,
        "stale_correct_share": None,
        "mcap_present_share": None,
        "tauric_coverage_share": None if tauric_cov is None else round(tauric_cov, 4),
        "unscorable_share": None if unscorable_share is None else round(unscorable_share, 4),
    }
    verdict = {"name": NAME_E2, "decides": DECIDES_E2, "pass": None}
    if scored:
        t_err = [_err_bp(ln["tauric_price"], ln["trade_price"]) for ln in scored]
        a_err = [_err_bp(ln["alpaca_route_price"], ln["trade_price"]) for ln in scored]
        right = 0
        for ln in scored:
            gap = (_parse(ln["trade_time"]) - _parse(ln["tauric_time"])).total_seconds()
            right += ln["tauric_stale"] == (gap > stale_after)
        # Tauric failures on complete days count as errors in the stale-correctness share.
        failures_in_scope = sum(1 for ln in usable_ref if not _tauric_ok(ln))
        metrics["tauric_median_err_bp"] = round(statistics.median(t_err), 4)
        metrics["alpaca_route_median_err_bp"] = round(statistics.median(a_err), 4)
        metrics["stale_correct_share"] = round(right / (len(scored) + failures_in_scope), 4)
        metrics["mcap_present_share"] = round(
            sum(1 for ln in scored if ln.get("tauric_has_mcap") is True) / len(scored), 4
        )
    if not expected:
        verdict["reason"] = "no symbol list configured"
    elif len(by_date) < MIN_SESSIONS:
        verdict["reason"] = f"need {MIN_SESSIONS} sessions"
    elif unscorable_share is None or unscorable_share > MAX_UNSCORABLE_SHARE:
        verdict["reason"] = "reference price missing"
    elif tauric_cov is None or tauric_cov < TAURIC_COVERAGE_MIN:
        verdict["pass"] = False
        verdict["reason"] = (
            f"Tauric quote missing on {round((1 - (tauric_cov or 0)) * 100)}% of snapshots"
        )
    elif alpaca_missing / len(with_ref) > MAX_UNSCORABLE_SHARE:
        verdict["reason"] = "Alpaca route price missing"
    elif len(complete) < MIN_SESSIONS:
        verdict["reason"] = "incomplete coverage"
    else:
        verdict["pass"] = bool(
            metrics["tauric_median_err_bp"] <= metrics["alpaca_route_median_err_bp"]
            and metrics["stale_correct_share"] >= STALE_CORRECT_MIN
        )
    return {"metrics": metrics, "verdicts": [verdict]}
