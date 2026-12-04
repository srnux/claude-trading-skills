# VENDORED from scripts/riskstats/riskstats.py by scripts/sync_riskstats.py — do not edit.
# Edit the source and re-run: python3 scripts/sync_riskstats.py
# Portions Copyright 2026 Tauric Research, Apache-2.0; ported and modified for claude-trading-skills.
"""Return and risk figures of a dated price series, beta against a benchmark, correlation.

Ported from TradingAgents (src/compute/risk.ts, correlation.ts, series.ts). Stdlib only.

Conventions (as in the original): simple daily returns between neighbouring closes; period returns
are ratios of closes; volatility is the sample standard deviation of daily returns times the square
root of the sessions in a year; VaR and expected shortfall are historical, one day, stated as positive
losses; Sortino divides the annualized mean excess return by the downside deviation (root mean square
of the daily shortfalls below the risk-free rate over every day, annualized); Calmar divides the
annualized return by the depth of the deepest drawdown. A figure needs enough returns to mean
something and is None, with a note, otherwise.

Rounding follows TradingAgents (JavaScript toFixed, ties away from zero): percentages and the
annualized figures 2 decimals, Sharpe/Sortino/Calmar/information ratio 3, beta/beta_se/corr/r2 4.
Series are lists of ISO dates and closes, oldest first; a None or non-finite close is dropped with
its date, never read as zero.
"""

from __future__ import annotations

import math
from datetime import date, datetime, timedelta
from decimal import ROUND_HALF_UP, Decimal

LEAST_VOL = 20
LEAST_VAR = 100
LEAST_SHORTFALL = 250
LEAST_BETA = 60
ANNUALIZED_DAYS = 90
SPLIT_LIKE = -0.45

_WINDOW_KEYS = ("1w", "1m", "3m", "6m", "ytd", "1y")


# --- series.ts ---------------------------------------------------------------------------------


def _round(value: float, digits: int = 2) -> float:
    """`value` to `digits` decimals as JavaScript's Number(x.toFixed(digits)) does."""
    q = Decimal(1).scaleb(-digits)
    return float(Decimal(value).quantize(q, rounding=ROUND_HALF_UP))


def _finite(value) -> bool:
    return (
        value is not None
        and not isinstance(value, bool)
        and isinstance(value, (int, float))
        and math.isfinite(value)
    )


def _align(series: list[tuple[str, list[str], list]]) -> tuple[list[list[float]], list[str]]:
    """Values of every series on the dates all of them have, sorted by date."""
    maps = []
    for label, dates, values in series:
        if len(dates) != len(values):
            raise ValueError(
                f"{label} has {len(dates)} dates and {len(values)} values; give one date per value"
            )
        maps.append({d: float(v) for d, v in zip(dates, values) if _finite(v)})
    shared = sorted(d for d in maps[0] if all(d in m for m in maps[1:]))
    return [[m[d] for d in shared] for m in maps], shared


def _simple_returns(values: list[float]) -> list[float]:
    return [values[i + 1] / values[i] - 1 for i in range(len(values) - 1)]


def _mean(values: list[float]) -> float:
    total = 0.0
    for v in values:  # plain left-to-right sum, as the original (sum() compensates since 3.12)
        total += v
    return total / len(values)


def _deviation(values: list[float]) -> float:
    m = _mean(values)
    total = 0.0
    for v in values:
        total += (v - m) ** 2
    return math.sqrt(total / (len(values) - 1))


# --- risk.ts -----------------------------------------------------------------------------------


def _iso(d: date) -> str:
    return d.isoformat()


def _window_starts(to: str) -> list[tuple[str, str]]:
    year, month, day = (int(p) for p in to.split("-"))

    def back(months: int) -> str:
        m0 = month - 1 - months
        y = year + m0 // 12
        m = m0 % 12 + 1
        nxt = date(y + (m // 12), m % 12 + 1, 1)
        last_day = (nxt - timedelta(days=1)).day
        return _iso(date(y, m, min(day, last_day)))

    return [
        ("1w", _iso(date(year, month, day) - timedelta(days=7))),
        ("1m", back(1)),
        ("3m", back(3)),
        ("6m", back(6)),
        ("ytd", _iso(date(year - 1, 12, 31))),
        ("1y", back(12)),
    ]


def _base_index(dates: list[str], start: str):
    for i in range(len(dates) - 1, -1, -1):
        if dates[i] <= start:
            return i
    return None


def _days(a: str, b: str) -> float:
    return (datetime.fromisoformat(b) - datetime.fromisoformat(a)).total_seconds() / 86400


def _drawdown(dates: list[str], closes: list[float]):
    peak = 0
    worst_depth, worst_peak, worst_trough = 0.0, 0, 0
    for i, close in enumerate(closes):
        if close > closes[peak]:
            peak = i
        depth = close / closes[peak] - 1
        if depth < worst_depth:
            worst_depth, worst_peak, worst_trough = depth, peak, i
    if worst_depth >= 0:
        return None
    level = closes[worst_peak]
    recovered = None
    for i in range(worst_trough + 1, len(closes)):
        if closes[i] >= level:
            recovered = dates[i]
            break
    return {
        "depth": worst_depth,
        "peak_date": dates[worst_peak],
        "trough_date": dates[worst_trough],
        "recovered_date": recovered,
    }


def _pct_text(value: float) -> str:
    return f"{value * 100:.1f}%"


def risk_of(
    dates: list[str],
    closes: list,
    periods_per_year: int = 252,
    risk_free_pct: float = 0.0,
) -> dict:
    """Return and risk figures of one price series (see module docstring)."""
    columns, shared = _align([("series", dates, closes)])
    px = columns[0]
    if len(px) < 2:
        raise ValueError(f"series has {len(px)} closes; returns need at least 2")
    if any(c <= 0 for c in px):
        raise ValueError("series has a close at or below zero, so its returns are not defined")
    notes: list[str] = []
    daily = _simple_returns(px)
    n = len(daily)
    first, last = px[0], px[-1]
    start, end = shared[0], shared[-1]
    span = _days(start, end)
    total = last / first - 1

    returns: dict = {}
    window_from: dict = {}
    by_key = dict(_window_starts(end))
    for key in _WINDOW_KEYS:
        at = _base_index(shared, by_key[key])
        if at is not None:
            returns[key] = _round((last / px[at] - 1) * 100)
            window_from[key] = shared[at]

    sqrt_year = math.sqrt(periods_per_year)
    vol = _deviation(daily) * sqrt_year if n >= LEAST_VOL else None
    recent = daily[-20:]
    vol20 = _deviation(recent) * sqrt_year if len(recent) >= LEAST_VOL else None
    if vol is None:
        notes.append(
            f"volatility, Sharpe and Sortino need at least {LEAST_VOL} daily returns; there are {n}"
        )

    ordered = sorted(daily)
    k = math.ceil(0.05 * n)
    var = -ordered[k - 1] if n >= LEAST_VAR else None
    shortfall = -_mean(ordered[:k]) if n >= LEAST_VAR else None
    if n < LEAST_VAR:
        notes.append(
            f"VaR and expected shortfall need at least {LEAST_VAR} daily returns; there are {n}"
        )
    elif n < LEAST_SHORTFALL:
        notes.append(f"expected shortfall rests on {k} worst days only")

    rf_daily = risk_free_pct / 100 / periods_per_year
    excess_mean = _mean([r - rf_daily for r in daily])
    sharpe = excess_mean * periods_per_year / vol if vol is not None and vol > 0 else None
    shortfalls = [min(0.0, r - rf_daily) ** 2 for r in daily]
    downside = math.sqrt(_mean(shortfalls) * periods_per_year)
    sortino = (
        excess_mean * periods_per_year / downside if vol is not None and downside > 0 else None
    )
    annualized = (1 + total) ** (365 / span) - 1 if span >= ANNUALIZED_DAYS else None
    deepest = _drawdown(shared, px)
    calmar = annualized / -deepest["depth"] if annualized is not None and deepest else None

    best = worst = 0
    for i, r in enumerate(daily):
        if r > daily[best]:
            best = i
        if r < daily[worst]:
            worst = i
        if r <= SPLIT_LIKE:
            notes.append(
                f"the {_pct_text(r)} move on {shared[i + 1]} looks like an unadjusted split or a "
                "data error; check it before relying on these figures"
            )

    def pick(i: int, positive: bool):
        r = daily[i]
        if (r > 0) if positive else (r < 0):
            return {"date": shared[i + 1], "return": _round(r * 100)}
        return None

    return {
        "from": start,
        "to": end,
        "last_close": last,
        "n_returns": n,
        "returns": returns,
        "window_from": window_from,
        "total": _round(total * 100),
        "annualized": None if annualized is None else _round(annualized * 100),
        "vol": None if vol is None else _round(vol * 100),
        "vol_20d": None if vol20 is None else _round(vol20 * 100),
        "var95": None if var is None else _round(var * 100),
        "es95": None if shortfall is None else _round(shortfall * 100),
        "sharpe": None if sharpe is None else _round(sharpe, 3),
        "sortino": None if sortino is None else _round(sortino, 3),
        "calmar": None if calmar is None else _round(calmar, 3),
        "max_drawdown": deepest
        and {
            "depth": _round(deepest["depth"] * 100),
            "peak_date": deepest["peak_date"],
            "trough_date": deepest["trough_date"],
            "recovered_date": deepest["recovered_date"],
        },
        "best_day": pick(best, True),
        "worst_day": pick(worst, False),
        "notes": notes,
    }


def relative_of(
    asset: tuple[list[str], list],
    bench: tuple[list[str], list],
    risk_free_pct: float = 0.0,
    periods_per_year: int = 252,
) -> dict:
    """Beta, its standard error, correlation, R2, alpha, tracking error, information ratio."""
    columns, shared = _align([("asset", asset[0], asset[1]), ("benchmark", bench[0], bench[1])])
    a, b = columns
    if any(c <= 0 for c in a + b):
        raise ValueError("a close at or below zero leaves returns undefined")
    ra, rb = _simple_returns(a), _simple_returns(b)
    n = len(ra)
    if n < LEAST_BETA:
        raise ValueError(
            f"asset and benchmark share {n} daily returns; beta needs at least {LEAST_BETA} "
            "(a longer period)"
        )
    per_year = periods_per_year
    ma, mb = _mean(ra), _mean(rb)
    cov = vb = va = 0.0
    for x, y in zip(ra, rb):
        cov += (x - ma) * (y - mb)
        vb += (y - mb) ** 2
        va += (x - ma) ** 2
    if vb == 0:
        raise ValueError("benchmark does not move over these dates")
    beta = cov / vb
    sse = 0.0
    for x, y in zip(ra, rb):
        e = x - ma - beta * (y - mb)
        sse += e * e
    se = math.sqrt(sse / (n - 2) / vb)
    corr = 0.0 if va == 0 else cov / math.sqrt(va * vb)
    rf = risk_free_pct / 100 / per_year
    alpha = (ma - rf - beta * (mb - rf)) * per_year
    active = [x - y for x, y in zip(ra, rb)]
    track_err = _deviation(active) * math.sqrt(per_year)
    notes = []
    if risk_free_pct == 0:
        notes.append(
            "with a risk-free rate of 0, alpha is the return in excess of what beta explains, "
            "not Jensen's alpha against cash"
        )
    return {
        "from": shared[0],
        "to": shared[-1],
        "n_returns": n,
        "beta": _round(beta, 4),
        "beta_se": _round(se, 4),
        "corr": _round(corr, 4),
        "r2": _round(corr**2, 4),
        "alpha": _round(alpha * 100),
        "tracking_error": _round(track_err * 100),
        "info_ratio": _round(_mean(active) * per_year / track_err, 3) if track_err > 0 else None,
        "notes": notes,
    }


# --- correlation.ts ----------------------------------------------------------------------------


def _pearson(xs: list[float], ys: list[float]):
    mx, my = _mean(xs), _mean(ys)
    cov = vx = vy = 0.0
    for x, y in zip(xs, ys):
        dx, dy = x - mx, y - my
        cov += dx * dy
        vx += dx * dx
        vy += dy * dy
    if vx == 0 or vy == 0:
        return None
    return max(-1.0, min(1.0, cov / math.sqrt(vx * vy)))


def correlate(series: dict) -> dict:
    """Pearson correlation of the simple returns of each series on the dates all of them share."""
    labels = list(series)
    columns, shared = _align([(label, series[label][0], series[label][1]) for label in labels])
    observations = len(columns[0]) if columns else 0
    points = max(0, observations - 1)
    if points < 3:
        raise ValueError(
            f"series share {observations} dates, so {points} returns; a correlation needs at least 3"
        )
    for label, column in zip(labels, columns):
        if any(v <= 0 for v in column):
            raise ValueError(
                f"{label} has a value at or below zero, so its returns are not defined"
            )
    rets = [_simple_returns(c) for c in columns]
    return {
        "labels": labels,
        "matrix": [[_pearson(r, c) for c in rets] for r in rets],
        "observations": observations,
        "from": shared[0],
        "to": shared[-1],
    }
