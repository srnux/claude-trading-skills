#!/usr/bin/env python3
"""Swing candidate metrics: relative strength, volume, risk, correlation and events, in EUR too.

For each candidate ticker this computes the figures a swing decision needs and writes them as
``reports/swing_metrics_<YYYY-MM-DD_HHMMSS>.json`` (keyed by ticker, plus ``correlation``,
``market_events``, ``fx`` and ``meta`` blocks) and a Markdown twin. Every figure comes from
script output, so a reader can cite it as ``<report>.json#<TICKER>.<field>``.

Price basis matters (plan D1): breakout volume, ATR and the last close use the ``levels`` bar
chain (split-only, "as traded" prices); returns, volatility, VaR, beta and correlation use the
``returns`` chain (dividend-adjusted). Candidates must be US-listed: non-US ``--tickers`` are
rejected with a stderr message and a report note. Non-US holdings (``.DE``, ``.CO``) join the
correlation via ``eu_bars``, which is yfinance; without yfinance they are skipped with a note.
A source that fails leaves the affected fields null with a note; it never stops the run.

Usage:
  python3 skills/swing-candidate-metrics/scripts/metrics.py \\
    --tickers LH:25 BDX ABBV --hold-days 15 \\
    --portfolio state/portfolio.md --output-dir reports/

Keys: FMP_API_KEY and/or ALPACA_API_KEY + ALPACA_SECRET_KEY (at least one); TAURIC_API_KEY is
optional (earnings date, analyst targets, dividend-adjusted bars). Event odds come from the
public Polymarket and Kalshi APIs (no key) and are context only.
"""

from __future__ import annotations

import argparse
import json
import math
import os
import sys
from datetime import date, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import _event_odds  # noqa: E402
import _fx  # noqa: E402
import _indicators  # noqa: E402
import _riskstats  # noqa: E402
import catalysts as _catalysts  # noqa: E402
import portfolio_reader  # noqa: E402
from _data_routes import Router, is_tauric_symbol  # noqa: E402

try:
    import yfinance as _yf
except ImportError:  # optional: only non-US holdings need it (eu_bars route)
    _yf = None

BENCHMARK = "SPY"
LEVELS_DAYS = 80
RETURNS_DAYS = 300
VOLUME_WINDOW = 50
ATR_PERIOD = 14
MIN_CORRELATION_ROWS = 60
FMP_STABLE = "https://financialmodelingprep.com/stable"
EVENTS_LABEL = "context only; never an input to a gate or a position size"

TICKER_FIELDS = (
    "last_close",
    "last_close_eur",
    "data_sources",
    "route_notes",
    "provisional_dates",
    "rs_vs_spy_3m",
    "rs_vs_spy_6m",
    "breakout_volume_ratio",
    "atr14",
    "atr14_eur",
    "atr_pct",
    "vol_1y",
    "vol_20d",
    "var95",
    "es95",
    "max_drawdown",
    "calmar",
    "beta",
    "beta_se",
    "sigma_hold_pct",
    "next_earnings",
    "earnings_in_hold",
    "earnings_near_hold_end",
    "hold_days",
    "hold_until",
    "analyst_target_mean",
    "analyst_target_mean_eur",
    "target_headroom_pct",
    "company_name",
    "catalysts",
)


_NEW_YORK = ZoneInfo("America/New_York")


class _Skip(Exception):
    """A source that cannot answer here; ``kind`` tells the router to try the next one."""

    def __init__(self, kind: str = "not_configured"):
        super().__init__(kind)
        self.kind = kind


def _finite(value) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def _round(value, digits: int = 2):
    return None if value is None else round(float(value), digits)


# --- sessions ----------------------------------------------------------------------------------


def sessions_until(today: date, day: date) -> int:
    """Weekday sessions after ``today`` up to and including ``day`` (holidays not removed)."""
    if day <= today:
        return 0
    count = 0
    current = today
    while current < day:
        current += timedelta(days=1)
        if current.weekday() < 5:
            count += 1
    return count


def session_after(today: date, sessions: int) -> date:
    """The calendar date ``sessions`` weekdays after ``today``."""
    current = today
    left = sessions
    while left > 0:
        current += timedelta(days=1)
        if current.weekday() < 5:
            left -= 1
    return current


def _parse_day(value):
    if value is None:
        return None
    try:
        return date.fromisoformat(str(value)[:10])
    except ValueError:
        return None


def earnings_in_hold(today: date, next_earnings, hold_days: int) -> bool:
    """True when the next earnings date falls within ``hold_days`` sessions from today."""
    day = _parse_day(next_earnings)
    if day is None or day < today:
        return False
    return sessions_until(today, day) <= hold_days


NEAR_HOLD_END_SESSIONS = 2


def earnings_near_hold_end(today: date, next_earnings, hold_days: int) -> bool:
    """True when earnings fall just after the computed hold end (within 2 weekday sessions).

    The hold end counts weekdays only, so an exchange holiday in the hold (Christmas, New Year,
    Thanksgiving ...) puts the real end one session later than computed. Earnings right after
    the computed end may therefore still be inside the hold.
    """
    day = _parse_day(next_earnings)
    if day is None or day < today:
        return False
    end = session_after(today, hold_days)
    return day > end and sessions_until(end, day) <= NEAR_HOLD_END_SESSIONS


# --- data layer --------------------------------------------------------------------------------


def unfinished_session(now: datetime):
    """Today's New York date while the US session can still be running, else None.

    Before 16:00 New York time on a weekday, a bar dated today is the session so far (live
    sources such as Alpaca and Tauric return it): its volume is partial and its close is the
    latest trade. Holidays and 13:00 early closes are not modelled; on those days a bar
    dated today does not exist or is dropped until 16:00, which costs nothing but that day.
    """
    ny = now.astimezone(_NEW_YORK)
    if ny.weekday() >= 5 or ny.hour >= 16:
        return None
    return ny.date().isoformat()


def _clean_rows(rows, purpose: str, provisional) -> list:
    """Ascending rows with a usable close; provisional sessions and empty bars dropped."""
    skip = set(provisional or [])
    by_date = {}
    for row in rows or []:
        if not isinstance(row, dict):
            continue
        day = str(row.get("date") or "")[:10]
        if not day or day in skip:
            continue
        close = row.get("close")
        if purpose == "returns" and _finite(row.get("adjClose")):
            close = row["adjClose"]
        if not _finite(close) or close <= 0:
            continue
        by_date[day] = {
            "date": day,
            "close": float(close),
            "high": row.get("high"),
            "low": row.get("low"),
            "volume": row.get("volume"),
        }
    return [by_date[d] for d in sorted(by_date)]


class MarketData:
    """Bars, next earnings date and analyst targets along the plan's D1 source chains.

    ``client`` is the generated ``FMPClient`` (bars for US symbols, routed by purpose);
    ``tauric`` is a ``TauricData`` or None; ``yf`` is the yfinance module or None.
    """

    def __init__(self, client, tauric=None, yf=None, fmp_enabled: bool = True):
        self.client = client
        self.tauric = tauric
        self.yf = yf
        self.fmp_enabled = fmp_enabled
        self.names: dict = {}
        # Set by build_report: a US bar with this date is unfinished and is dropped.
        self.unfinished_session = None
        self._eu = Router({"yfinance": self._yf_bars})
        self._earnings = Router(
            {
                "tauric": self._tauric_earnings,
                "fmp": self._fmp_earnings,
                "yfinance": self._yf_earnings,
            }
        )
        self._analyst = Router({"tauric": self._tauric_analyst, "fmp": self._fmp_analyst})
        self._news = Router({"tauric": self._tauric_news})
        self._profile = Router({"tauric": self._tauric_profile, "fmp": self._fmp_profile})

    # bars

    def bars(self, symbol: str, days: int, purpose: str) -> dict:
        """``{"rows", "source", "notes", "provisional_dates", "price_basis"}`` for a symbol."""
        notes: list = []
        try:
            if is_tauric_symbol(symbol):
                data = self.client.get_historical_prices(symbol, days=days, purpose=purpose)
                notes = list(getattr(self.client, "last_route_notes", []) or [])
                source = getattr(self.client, "last_route_source", None)
            else:
                routed = self._eu.fetch("eu_bars", symbol, days)
                data, source, notes = routed.data, routed.source, list(routed.notes)
                if self.yf is None:
                    notes.append("yfinance not installed (pip install yfinance)")
        except Exception as exc:  # noqa: BLE001 - a broken source leaves nulls, never a crash
            data, source = None, None
            notes.append(f"failed ({type(exc).__name__}: {exc})")
        if isinstance(data, dict):
            rows = data.get("historical") or []
            source = data.get("dataSource") or source
            provisional = list(data.get("provisional_dates") or [])
            basis = data.get("price_basis")
        else:
            rows, provisional, basis = data or [], [], None
        today = self.unfinished_session
        if today and is_tauric_symbol(symbol) and today not in provisional:
            if any(str((r or {}).get("date") or "")[:10] == today for r in rows):
                provisional.append(today)
                notes.append(f"unfinished session {today} dropped (US market still open)")
        if purpose == "returns" and basis is None and rows:
            basis = (rows[0] or {}).get("price_basis")
        cleaned = _clean_rows(rows, purpose, provisional)
        if not cleaned:
            notes.append("no usable bars")
        return {
            "rows": cleaned,
            "source": source if cleaned else None,
            "notes": notes,
            "provisional_dates": provisional,
            "price_basis": basis,
        }

    def _yf_bars(self, symbol: str, days: int):
        if self.yf is None:
            raise _Skip("not_configured")
        try:
            frame = self.yf.Ticker(symbol).history(period="2y", auto_adjust=True)
        except Exception:  # noqa: BLE001 - any yfinance failure only skips this symbol
            raise _Skip("unavailable") from None
        if frame is None or frame.empty:
            return None
        rows = []
        for stamp, row in frame.iterrows():
            rows.append(
                {
                    "date": stamp.strftime("%Y-%m-%d"),
                    "high": _num(row.get("High")),
                    "low": _num(row.get("Low")),
                    "close": _num(row.get("Close")),
                    "volume": _num(row.get("Volume")),
                }
            )
        rows = rows[-days:]
        return {
            "historical": rows,
            "dataSource": "yfinance",
            "price_basis": "split_dividend_adjusted",
        }

    # names

    def _remember_name(self, symbol: str, answer) -> None:
        name = ((answer or {}).get("instrument") or {}).get("name") if answer else None
        if name and symbol not in self.names:
            self.names[symbol] = name

    def company_name(self, symbol: str):
        return self.names.get(symbol)

    # news and profile (the catalyst check searches news by company name)

    def fetch(self, capability: str, *args, **kw):
        """Route ``news`` (query, since=, until=, limit=) or ``profile`` (symbol -> name)."""
        if capability == "news":
            return self._news.fetch("news", *args, **kw)
        if capability == "profile":
            return self._profile.fetch("profile", *args, **kw)
        raise ValueError(f"unsupported capability {capability!r}")

    def _tauric_news(self, query: str, **kw):
        if self.tauric is None:
            raise _Skip("not_configured")
        return self.tauric.news_search(query, **kw)

    def _tauric_profile(self, symbol: str):
        if self.tauric is None:
            raise _Skip("not_configured")
        answer = self.tauric.profile(symbol)
        self._remember_name(symbol, answer)
        return _catalysts._name_of(answer)

    def _fmp_profile(self, symbol: str):
        if not self.fmp_enabled:
            raise _Skip("not_configured")
        rows = self.client._rate_limited_get(
            f"{FMP_STABLE}/profile", {"symbol": symbol}, quiet=True
        )
        row = rows[0] if isinstance(rows, list) and rows and isinstance(rows[0], dict) else {}
        return _catalysts._name_of(row)

    # earnings_next

    def earnings_next(self, symbol: str, today: date) -> tuple:
        """(next earnings ISO date or None, source, notes)."""
        try:
            routed = self._earnings.fetch("earnings_next", symbol, today)
        except Exception as exc:  # noqa: BLE001 - a broken source never stops the run
            return None, None, [f"failed ({type(exc).__name__})"]
        return (routed.data, routed.source, list(routed.notes))

    def _tauric_earnings(self, symbol: str, today: date):
        if self.tauric is None:
            raise _Skip("not_configured")
        answer = self.tauric.calendar(symbol)
        self._remember_name(symbol, answer)
        day = _parse_day(((answer or {}).get("earnings") or {}).get("earnings_date"))
        return day.isoformat() if day and day >= today else None

    def _fmp_earnings(self, symbol: str, today: date):
        if not self.fmp_enabled:
            raise _Skip("not_configured")
        rows = self.client._rate_limited_get(
            f"{FMP_STABLE}/earnings", {"symbol": symbol}, quiet=True
        )
        days = [
            _parse_day(r.get("date"))
            for r in (rows if isinstance(rows, list) else [])
            if isinstance(r, dict)
        ]
        upcoming = sorted(d for d in days if d and d >= today)
        return upcoming[0].isoformat() if upcoming else None

    def _yf_earnings(self, symbol: str, today: date):
        if self.yf is None:
            raise _Skip("not_configured")
        try:
            calendar = self.yf.Ticker(symbol).calendar
        except Exception:  # noqa: BLE001
            raise _Skip("unavailable") from None
        found = calendar.get("Earnings Date") if isinstance(calendar, dict) else None
        if not isinstance(found, (list, tuple)):
            found = [found] if found else []
        upcoming = sorted(d for d in (_parse_day(x) for x in found) if d and d >= today)
        return upcoming[0].isoformat() if upcoming else None

    # analyst

    def analyst(self, symbol: str) -> tuple:
        """(analyst dict with target_mean/high/low or None, source, notes)."""
        try:
            routed = self._analyst.fetch("analyst", symbol)
        except Exception as exc:  # noqa: BLE001
            return None, None, [f"failed ({type(exc).__name__})"]
        return routed.data, routed.source, list(routed.notes)

    def _tauric_analyst(self, symbol: str):
        if self.tauric is None:
            raise _Skip("not_configured")
        answer = self.tauric.analyst(symbol)
        self._remember_name(symbol, answer)
        if not answer or not _finite(answer.get("target_mean_price")):
            return None
        return {
            "target_mean": float(answer["target_mean_price"]),
            "target_high": _num(answer.get("target_high_price")),
            "target_low": _num(answer.get("target_low_price")),
            "analysts": answer.get("number_of_analysts"),
            "recommendation": answer.get("recommendation"),
        }

    def _fmp_analyst(self, symbol: str):
        if not self.fmp_enabled:
            raise _Skip("not_configured")
        rows = self.client._rate_limited_get(
            f"{FMP_STABLE}/price-target-consensus", {"symbol": symbol}, quiet=True
        )
        row = rows[0] if isinstance(rows, list) and rows and isinstance(rows[0], dict) else {}
        if not _finite(row.get("targetConsensus")):
            return None
        return {
            "target_mean": float(row["targetConsensus"]),
            "target_high": _num(row.get("targetHigh")),
            "target_low": _num(row.get("targetLow")),
            "analysts": None,
            "recommendation": None,
        }


def _num(value):
    try:
        out = float(value)
    except (TypeError, ValueError):
        return None
    return out if math.isfinite(out) else None


# --- per-ticker metrics ------------------------------------------------------------------------


def _risk(rows: list, notes: list, label: str):
    if not rows:
        return None
    try:
        return _riskstats.risk_of([r["date"] for r in rows], [r["close"] for r in rows])
    except ValueError as exc:
        notes.append(f"{label}: {exc}")
        return None


def _volume_ratio(rows: list):
    volumes = [r.get("volume") for r in rows]
    if len(volumes) < 2 or not _finite(volumes[-1]):
        return None
    prior = [v for v in volumes[-VOLUME_WINDOW - 1 : -1] if _finite(v)]
    if not prior or sum(prior) <= 0:
        return None
    return _round(volumes[-1] / (sum(prior) / len(prior)), 2)


def _atr(rows: list, notes: list):
    highs = [r.get("high") for r in rows]
    lows = [r.get("low") for r in rows]
    closes = [r["close"] for r in rows]
    try:
        series = _indicators.atr(highs, lows, closes, ATR_PERIOD)
    except (ValueError, TypeError) as exc:
        notes.append(f"atr14: {exc}")
        return None
    return series[-1] if series and series[-1] is not None else None


def ticker_metrics(ticker, hold_days, data, rate, today, spy_rows, spy_risk) -> tuple:
    """(metrics dict, returns rows) for one candidate."""
    out = dict.fromkeys(TICKER_FIELDS)
    out["hold_days"] = hold_days
    out["hold_until"] = session_after(today, hold_days).isoformat()
    notes: list = []
    sources: dict = {}

    levels = data.bars(ticker, LEVELS_DAYS, "levels")
    returns = data.bars(ticker, RETURNS_DAYS, "returns")
    sources["bars_levels"] = levels["source"]
    sources["bars_returns"] = returns["source"]
    notes += [f"bars_levels: {n}" for n in levels["notes"]]
    notes += [f"bars_returns: {n}" for n in returns["notes"]]
    if returns["price_basis"]:
        sources["returns_price_basis"] = returns["price_basis"]
    out["provisional_dates"] = sorted(
        set(levels["provisional_dates"]) | set(returns["provisional_dates"])
    )

    lv = levels["rows"]
    if lv:
        last = lv[-1]["close"]
        out["last_close"] = _round(last, 4)
        out["last_close_eur"] = _fx.eur(last, rate)
        out["breakout_volume_ratio"] = _volume_ratio(lv)
        atr = _atr(lv, notes)
        if atr is not None:
            out["atr14"] = _round(atr, 4)
            out["atr14_eur"] = _fx.eur(atr, rate)
            out["atr_pct"] = _round(atr / last * 100, 2)

    rt = returns["rows"]
    risk = _risk(rt, notes, "risk")
    if risk:
        notes += [f"risk: {n}" for n in risk.get("notes") or []]
        out["vol_1y"] = risk["vol"]
        out["vol_20d"] = risk["vol_20d"]
        out["var95"] = risk["var95"]
        out["es95"] = risk["es95"]
        out["max_drawdown"] = risk["max_drawdown"]
        out["calmar"] = risk["calmar"]
        if risk["vol"] is not None:
            out["sigma_hold_pct"] = _round(risk["vol"] * math.sqrt(hold_days / 252), 2)
        if spy_risk:
            for key, field in (("3m", "rs_vs_spy_3m"), ("6m", "rs_vs_spy_6m")):
                mine = risk["returns"].get(key)
                bench = spy_risk["returns"].get(key)
                if mine is not None and bench is not None:
                    out[field] = _round(mine - bench, 2)
        if spy_rows:
            try:
                rel = _riskstats.relative_of(
                    ([r["date"] for r in rt], [r["close"] for r in rt]),
                    ([r["date"] for r in spy_rows], [r["close"] for r in spy_rows]),
                )
                out["beta"] = rel["beta"]
                out["beta_se"] = rel["beta_se"]
            except ValueError as exc:
                notes.append(f"beta: {exc}")
        else:
            notes.append(f"beta: no {BENCHMARK} bars")

    next_earnings, source, enotes = data.earnings_next(ticker, today)
    sources["earnings_next"] = source
    notes += [f"earnings_next: {n}" for n in enotes]
    out["next_earnings"] = next_earnings
    out["earnings_in_hold"] = earnings_in_hold(today, next_earnings, hold_days)
    out["earnings_near_hold_end"] = earnings_near_hold_end(today, next_earnings, hold_days)
    if out["earnings_near_hold_end"]:
        notes.append(
            f"earnings {next_earnings} fall just after the computed hold end "
            f"{session_after(today, hold_days).isoformat()}; exchange holidays are not removed, "
            "so they may still be inside the hold"
        )

    analyst, source, anotes = data.analyst(ticker)
    sources["analyst"] = source
    notes += [f"analyst: {n}" for n in anotes]
    if analyst:
        target = analyst["target_mean"]
        out["analyst_target_mean"] = _round(target, 2)
        out["analyst_target_mean_eur"] = _fx.eur(target, rate)
        if out["last_close"]:
            out["target_headroom_pct"] = _round((target / out["last_close"] - 1) * 100, 2)
    else:
        notes.append("analyst: no target from any source; analyst fields are null")

    out["company_name"] = data.company_name(ticker)
    try:
        out["catalysts"] = list(
            _catalysts.find_catalysts(ticker, out["company_name"], lv, data) or []
        )
    except Exception as exc:  # noqa: BLE001 - the catalyst check is context only
        out["catalysts"] = []
        notes.append(f"catalysts: failed ({type(exc).__name__})")

    out["data_sources"] = sources
    out["route_notes"] = notes
    return out, rt


# --- report blocks -----------------------------------------------------------------------------


def correlation_block(candidates: list, holdings: list, candidate_rows: dict, data) -> dict:
    """Pearson correlation of daily returns: candidates first, then holdings."""
    notes: list = []
    series: dict = {}
    for ticker in candidates:
        rows = candidate_rows.get(ticker) or []
        if len(rows) >= MIN_CORRELATION_ROWS:
            series[ticker] = rows
        else:
            notes.append(f"{ticker}: {len(rows)} return bars, left out")
    holding_labels = []
    for holding in holdings:
        ticker = holding.get("ticker")
        if not ticker:
            notes.append(f"holding '{holding.get('name')}' has no symbol, left out")
            continue
        if ticker in series:  # a candidate that is also held, or a repeated holding
            if ticker not in holding_labels:
                holding_labels.append(ticker)
            continue
        got = data.bars(ticker, RETURNS_DAYS, "returns")
        if len(got["rows"]) < MIN_CORRELATION_ROWS:
            why = "; ".join(got["notes"]) or "too few bars"
            notes.append(f"holding {ticker}: left out ({why})")
            continue
        series[ticker] = got["rows"]
        holding_labels.append(ticker)
    block = {
        "basis": "daily simple returns of returns-chain (dividend-adjusted) bars",
        "labels": list(series),
        "candidates": [t for t in candidates if t in series],
        "holdings": holding_labels,
        "matrix": None,
        "observations": 0,
        "notes": notes,
    }
    if len(series) < 2:
        notes.append("fewer than two series; no correlation")
        return block
    try:
        got = _riskstats.correlate(
            {k: ([r["date"] for r in v], [r["close"] for r in v]) for k, v in series.items()}
        )
    except ValueError as exc:
        notes.append(f"correlation: {exc}")
        return block
    block["matrix"] = [[_round(x, 3) for x in row] for row in got["matrix"]]
    block["observations"] = got["observations"]
    block["from"] = got.get("from")
    block["to"] = got.get("to")
    return block


def _default_events(start, end):
    return _event_odds.events_in_window(start, end)


def events_block(today: date, hold_days: int, rate, events_fn) -> dict:
    end = session_after(today, hold_days)
    block = {
        "context_only": True,
        "label": EVENTS_LABEL,
        "window": {"from": today.isoformat(), "to": end.isoformat()},
        "events": [],
        "unavailable": [],
        "notes": [],
    }
    if events_fn is None:
        block["notes"].append("event odds skipped (--no-events)")
        return block
    try:
        odds = events_fn(today, end)
        odds = [] if odds is None else odds
    except Exception as exc:  # noqa: BLE001 - context only, never break the run
        block["notes"].append(f"event odds unavailable ({type(exc).__name__}: {exc})")
        block["unavailable"] = ["all"]
        return block
    block["unavailable"] = list(getattr(odds, "unavailable", []) or [])
    block["notes"].extend(getattr(odds, "notes", []) or [])
    for item in odds:
        item = dict(item)
        item["volume_usd_eur"] = _fx.eur(item.get("volume_usd"), rate)
        block["events"].append(item)
    return block


def build_report(
    tickers, hold_days, holdings, data, rate, today, now, events_fn=None, hold_by_ticker=None
) -> dict:
    """The whole JSON report (keyed by ticker, plus correlation, market_events, fx, meta).

    ``hold_days`` is the default hold in sessions; ``hold_by_ticker`` overrides it per ticker
    (``{"LH": 25}``). The event-odds window covers the longest hold."""
    holds = {t: int((hold_by_ticker or {}).get(t, hold_days)) for t in tickers}
    if isinstance(data, MarketData):
        data.unfinished_session = unfinished_session(now)
    spy = data.bars(BENCHMARK, RETURNS_DAYS, "returns")
    spy_notes: list = [f"{BENCHMARK} bars_returns: {n}" for n in spy["notes"]]
    spy_risk = _risk(spy["rows"], spy_notes, f"{BENCHMARK} risk")
    report: dict = {}
    candidate_rows: dict = {}
    for ticker in tickers:
        report[ticker], candidate_rows[ticker] = ticker_metrics(
            ticker, holds[ticker], data, rate, today, spy["rows"], spy_risk
        )
    report["correlation"] = correlation_block(tickers, holdings, candidate_rows, data)
    longest = max(holds.values(), default=hold_days)
    report["market_events"] = events_block(today, longest, rate, events_fn)
    report["fx"] = _fx.to_json(rate)
    report["meta"] = {
        "generated_at": now.strftime("%Y-%m-%dT%H:%M:%S%z"),
        "as_of": today.isoformat(),
        "hold_days": hold_days,
        "hold_until": session_after(today, hold_days).isoformat(),
        "hold_days_by_ticker": holds,
        "benchmark": BENCHMARK,
        "benchmark_source": spy["source"],
        "tickers": list(tickers),
        "holdings": holdings,
        "notes": spy_notes,
    }
    return report


# --- Markdown ----------------------------------------------------------------------------------


def _money(value, rate) -> str:
    return "n/a" if value is None else _fx.usd_eur(value, rate)


def _pct(value, signed: bool = False) -> str:
    if value is None:
        return "n/a"
    return f"{value:+.2f}%" if signed else f"{value:.2f}%"


def _plain(value, fmt: str = "{:.2f}") -> str:
    return "n/a" if value is None else fmt.format(value)


def _events_table(events: list, rate) -> list:
    """The most traded liquid markets per topic, then a line counting the rest (the JSON keeps
    every market)."""
    shown, hidden = _event_odds.shortlist(events)
    lines = [
        "| Topic | Source | Question | Odds | Volume | Link |",
        "|-------|--------|----------|------|--------|------|",
    ]
    for item in shown:
        odds = ", ".join(
            f"{o.get('name')} {float(o.get('price') or 0) * 100:.1f}%"
            for o in item.get("outcomes") or []
        )
        volume = _money(item.get("volume_usd"), rate)
        question = str(item.get("question") or "").replace("|", "/")
        lines.append(
            f"| {item.get('topic')} | {item.get('source')} | {question} | {odds} | {volume} | "
            f"{item.get('url') or ''} |"
        )
    if not shown:
        lines = []
    note = _event_odds.hidden_note(hidden)
    if note:
        lines += ["", note] if lines else [note]
    return lines


def _hold_overrides(report: dict) -> str:
    """'; LH 25 sessions (to 2027-01-08)' for every ticker whose hold is not the default."""
    meta = report["meta"]
    parts = [
        f"{t} {h} sessions (to {report[t]['hold_until']})"
        for t, h in (meta.get("hold_days_by_ticker") or {}).items()
        if h != meta["hold_days"]
    ]
    return f"; {', '.join(parts)}" if parts else ""


def parse_tickers(values) -> tuple:
    """``(tickers, hold_by_ticker)`` from ``--tickers`` values; ``LH:25`` sets LH's hold to 25
    sessions. Upper-cased, first occurrence wins. Raises ValueError on a bad hold."""
    tickers, holds = [], {}
    for raw in values:
        text = raw.strip()
        if not text:
            continue
        symbol, sep, hold = text.partition(":")
        symbol = symbol.strip().upper()
        days = None
        if sep:
            try:
                days = int(hold)
            except ValueError:
                raise ValueError(f"bad hold in {raw!r}: use TICKER:SESSIONS, e.g. LH:25") from None
            if days < 1:
                raise ValueError(f"bad hold in {raw!r}: sessions must be at least 1")
        if symbol in tickers:
            continue
        tickers.append(symbol)
        if days is not None:
            holds[symbol] = days
    return tickers, holds


def render_markdown(report: dict, rate) -> str:
    meta = report["meta"]
    tickers = meta["tickers"]
    lines = [
        f"# Swing Candidate Metrics — {meta['as_of']}",
        "",
        f"Generated {meta['generated_at']}. Hold period: {meta['hold_days']} sessions "
        f"(to {meta['hold_until']}){_hold_overrides(report)}. Benchmark: {meta['benchmark']}.",
        "",
    ]
    if rate is not None:
        # Not _fx.note(): its "$1.0800" rate would read as a USD amount without a EUR value.
        lines += [
            f"Euro values use EUR/USD {rate.rate:.4f} ({rate.source}, {rate.as_of}); broker EUR "
            "quotes from European venues can differ by a few cents.",
            "",
        ]
    else:
        lines += ["Euro values are off (--no-eur or no EUR/USD rate); amounts are in USD.", ""]
    lines += [
        "## Price and momentum",
        "",
        "| Ticker | Last close | RS vs SPY 3m | RS vs SPY 6m | Breakout volume | ATR14 | ATR % |",
        "|--------|------------|--------------|--------------|-----------------|-------|-------|",
    ]
    for t in tickers:
        m = report[t]
        lines.append(
            f"| {t} | {_money(m['last_close'], rate)} | {_pct(m['rs_vs_spy_3m'], True)} | "
            f"{_pct(m['rs_vs_spy_6m'], True)} | {_plain(m['breakout_volume_ratio'], '{:.2f}x')} | "
            f"{_money(m['atr14'], rate)} | {_pct(m['atr_pct'])} |"
        )
    lines += [
        "",
        "## Risk",
        "",
        "| Ticker | Vol 1y | Vol 20d | VaR95 (1 day) | ES95 (1 day) | Max drawdown | Calmar | "
        "Beta (± se) | Move over hold (1σ) |",
        "|--------|--------|---------|---------------|--------------|--------------|--------|"
        "-------------|---------------------|",
    ]
    for t in tickers:
        m = report[t]
        dd = m["max_drawdown"]
        dd_text = f"{dd['depth']:.2f}% ({dd['peak_date']} → {dd['trough_date']})" if dd else "n/a"
        beta = (
            f"{m['beta']:.2f} (± {m['beta_se']:.2f})"
            if m["beta"] is not None and m["beta_se"] is not None
            else "n/a"
        )
        lines.append(
            f"| {t} | {_pct(m['vol_1y'])} | {_pct(m['vol_20d'])} | {_pct(m['var95'])} | "
            f"{_pct(m['es95'])} | {dd_text} | {_plain(m['calmar'])} | {beta} | "
            f"±{_pct(m['sigma_hold_pct'])} |"
        )
    lines += [
        "",
        "## Earnings, analyst targets and catalysts",
        "",
        "| Ticker | Next earnings | In hold? | Analyst target (mean) | Headroom | Catalysts |",
        "|--------|---------------|----------|-----------------------|----------|-----------|",
    ]
    for t in tickers:
        m = report[t]
        lines.append(
            f"| {t} | {m['next_earnings'] or 'n/a'} | "
            f"{'YES' if m['earnings_in_hold'] else 'no'}"
            f"{' (near hold end)' if m.get('earnings_near_hold_end') else ''} | "
            f"{_money(m['analyst_target_mean'], rate)} | "
            f"{_pct(m['target_headroom_pct'], True)} | {len(m['catalysts'] or [])} |"
        )

    corr = report["correlation"]
    lines += ["", "## Correlation (candidates and holdings)", ""]
    if corr["matrix"]:
        labels = corr["labels"]
        held = set(corr["holdings"])
        names = [f"{lab} (held)" if lab in held else lab for lab in labels]
        lines.append("| | " + " | ".join(names) + " |")
        lines.append("|---" * (len(labels) + 1) + "|")
        for name, row in zip(names, corr["matrix"]):
            lines.append(f"| {name} | " + " | ".join(_plain(v) for v in row) + " |")
        lines += [
            "",
            f"{corr['observations']} shared trading days ({corr.get('from')} to "
            f"{corr.get('to')}), {corr['basis']}.",
        ]
    else:
        lines.append("No correlation matrix (see notes).")
    for note in corr["notes"]:
        lines.append(f"- Note: {note}")

    events = report["market_events"]
    lines += [
        "",
        "## Market events in hold",
        "",
        f"_Prediction-market odds from Polymarket and Kalshi for events that resolve between "
        f"{events['window']['from']} and {events['window']['to']}: {events['label']}._",
        "",
    ]
    if events["events"]:
        lines += _events_table(events["events"], rate)
        if events.get("unavailable"):
            lines.append(f"Partial: event odds unavailable for {', '.join(events['unavailable'])}.")
    elif events.get("unavailable"):
        lines.append(f"Event odds unavailable ({', '.join(events['unavailable'])}).")
    else:
        lines.append("No market events found in the hold window.")
    for note in events["notes"]:
        lines.append(f"- Note: {note}")

    lines += ["", "## Data sources and notes", ""]
    for t in tickers:
        m = report[t]
        sources = ", ".join(f"{k}={v or 'none'}" for k, v in m["data_sources"].items())
        lines.append(f"- **{t}**: {sources}")
        if m["provisional_dates"]:
            lines.append(f"  - provisional sessions left out: {', '.join(m['provisional_dates'])}")
        for note in m["route_notes"]:
            lines.append(f"  - {note}")
    for note in meta["notes"]:
        lines.append(f"- {note}")
    lines += [
        "",
        "## What the columns mean",
        "",
        "- **RS vs SPY 3m / 6m**: the stock's return minus the S&P 500 ETF's return over the "
        "same window, in percentage points. Positive means it beat the market.",
        "- **Breakout volume**: the last session's volume divided by the average of the 50 "
        "sessions before it. Above 1.5x means unusually heavy trading.",
        "- **ATR14**: the average daily price range over 14 sessions (as traded); ATR % is it "
        "as a share of the price. Stops closer than about 1.5x ATR get hit by normal noise.",
        "- **Vol 1y / 20d**: annualised volatility, how much the price swings in a year.",
        "- **VaR95 / ES95**: on the worst 5% of days the stock fell at least VaR95; ES95 is the "
        "average fall on those days.",
        "- **Max drawdown**: the largest fall from a peak in the last year. **Calmar** is the "
        "annual return divided by that fall (higher is better).",
        "- **Beta**: how much the stock moves when the market moves 1%; ± se is its uncertainty.",
        "- **Move over hold (1σ)**: a typical price move over the hold period (about two times "
        "in three the move stays inside it).",
        "- **In hold?**: whether the next earnings report falls inside the hold period.",
        "- **Headroom**: how far the average analyst target is above (+) or below (−) the "
        "price; a small or negative headroom is a ceiling warning.",
        "",
    ]
    return "\n".join(lines)


# --- CLI ---------------------------------------------------------------------------------------


_ROUTES_RESTORE: list = []


def restore_routes() -> None:
    """Put MARKET_DATA_ROUTES back to its value from before ``data_from_env`` changed it."""
    while _ROUTES_RESTORE:
        previous = _ROUTES_RESTORE.pop(0)
        if previous is None:
            os.environ.pop("MARKET_DATA_ROUTES", None)
        else:
            os.environ["MARKET_DATA_ROUTES"] = previous


def data_from_env():
    """The live data layer, or None when neither an FMP nor an Alpaca key is set."""
    fmp_key = (os.getenv("FMP_API_KEY") or "").strip()
    alpaca = bool(os.getenv("ALPACA_API_KEY") and os.getenv("ALPACA_SECRET_KEY"))
    if not fmp_key and not alpaca:
        print(
            "error: set FMP_API_KEY or ALPACA_API_KEY + ALPACA_SECRET_KEY (at least one).",
            file=sys.stderr,
        )
        return None
    if not fmp_key:
        if (os.getenv("MARKET_DATA_SOURCE") or "").strip().lower() == "fmp":
            print("error: MARKET_DATA_SOURCE=fmp needs FMP_API_KEY.", file=sys.stderr)
            return None
        # Without an FMP key, keep FMP out of the bar and quote chains.
        if not (os.getenv("MARKET_DATA_ROUTES") or "").strip():
            # The generated clients read os.environ at call time, so the override has to live in
            # the environment for the run; main() puts the previous value back afterwards.
            _ROUTES_RESTORE.append(os.environ.get("MARKET_DATA_ROUTES"))
            os.environ["MARKET_DATA_ROUTES"] = (
                "bars_levels=alpaca,tauric;bars_returns=tauric,alpaca;quotes=tauric,alpaca"
            )
    from _tauric_data import TauricData
    from fmp_client import FMPClient

    client = FMPClient(api_key=fmp_key or "not-set")
    return MarketData(client, tauric=TauricData.from_env(), yf=_yf, fmp_enabled=bool(fmp_key))


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument(
        "--tickers",
        nargs="+",
        required=True,
        help="candidate tickers, US-listed only (e.g. LH BDX); TICKER:SESSIONS sets that "
        "ticker's own hold (LH:25); .DE/.CO and other non-US symbols are rejected",
    )
    parser.add_argument(
        "--hold-days",
        type=int,
        default=15,
        help="hold period in sessions for tickers without their own (TICKER:SESSIONS)",
    )
    parser.add_argument(
        "--portfolio",
        default="state/portfolio.md",
        help="portfolio Markdown file whose holdings join the correlation",
    )
    parser.add_argument("--output-dir", default="reports/", help="where the reports go")
    parser.add_argument(
        "--no-events", action="store_true", help="skip the Polymarket / Kalshi event odds"
    )
    _fx.add_cli_flags(parser)
    return parser


def main(argv=None, data=None, events_fn=None, now=None) -> int:
    try:
        return _run(argv, data, events_fn, now)
    finally:
        restore_routes()


def _run(argv, data, events_fn, now) -> int:
    args = _parser().parse_args(argv)
    if args.hold_days < 1:
        print("error: --hold-days must be at least 1", file=sys.stderr)
        return 1
    try:
        wanted, hold_by_ticker = parse_tickers(args.tickers)
    except ValueError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    tickers = [t for t in wanted if is_tauric_symbol(t)]
    rejected = [t for t in wanted if t not in tickers]
    if rejected:
        print(
            "warning: candidates must be US-listed; rejected: " + ", ".join(rejected),
            file=sys.stderr,
        )
    if not tickers:
        print("error: no US-listed candidate left in --tickers", file=sys.stderr)
        return 1
    rate = _fx.from_args(args)  # resolved once, used for JSON and Markdown
    if data is None:
        data = data_from_env()
        if data is None:
            return 1
    if events_fn is None and not args.no_events:
        events_fn = _default_events
    elif args.no_events:
        events_fn = None
    now = (now or datetime.now()).astimezone()
    today = now.date()

    portfolio = Path(args.portfolio)
    holdings = portfolio_reader.read_holdings(portfolio)
    report = build_report(
        tickers, args.hold_days, holdings, data, rate, today, now, events_fn, hold_by_ticker
    )
    if rejected:
        report["meta"]["notes"].append(
            "rejected non-US candidates (US-listed only): " + ", ".join(rejected)
        )
        report["meta"]["rejected_tickers"] = rejected
    if not portfolio.exists():
        report["meta"]["notes"].append(f"portfolio file {portfolio} not found; no holdings")

    out_dir = Path(args.output_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    stem = out_dir / f"swing_metrics_{now.strftime('%Y-%m-%d_%H%M%S')}"
    json_path = stem.with_suffix(".json")
    md_path = stem.with_suffix(".md")
    json_path.write_text(json.dumps(report, indent=2, default=str) + "\n", encoding="utf-8")
    md_path.write_text(render_markdown(report, rate), encoding="utf-8")
    print(f"Wrote {json_path}")
    print(f"Wrote {md_path}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
