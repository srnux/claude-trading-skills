# VENDORED from scripts/riskstats/indicators.py by scripts/sync_riskstats.py — do not edit.
# Edit the source and re-run: python3 scripts/sync_riskstats.py
# Portions Copyright 2026 Tauric Research, Apache-2.0; ported and modified for claude-trading-skills.
"""Technical indicators of daily bars, crossings, and facts over a window.

Ported from TradingAgents (src/compute/indicators.ts). Stdlib only.

Every series is a list aligned with the input, oldest first, with None where there is no value yet
(the warm-up) or where the formula is undefined (a range of zero). Where published definitions leave
a choice, TA-Lib's convention is used: EMAs are seeded with the simple mean of the first n values,
RSI/ATR/ADX use Wilder's smoothing, Bollinger bands use the population standard deviation, MACD's
two EMAs both start on the slow one's first session and its signal is seeded with the mean of the
line's first values. Values are not rounded (as in the original). Plain loops are used for sums so the
floating-point order matches the original.
"""

from __future__ import annotations

import math


def _require(values, name, what="close"):
    """Raise ValueError for the first None (or non-finite) value, naming the indicator."""
    for i, v in enumerate(values):
        if v is None or (isinstance(v, float) and not math.isfinite(v)):
            raise ValueError(f"{name} needs a {what} for every session; missing at index {i}")


def _require_range(highs, lows, closes, name):
    _require(highs, name, "high")
    _require(lows, name, "low")
    _require(closes, name, "close")


def sma(values, n):
    """Simple moving average: the mean of the last n values, from the n-th value."""
    _require(values, "sma")
    out = [None] * len(values)
    total = 0.0
    for i, value in enumerate(values):
        total += value
        if i >= n:
            total -= values[i - n]
        if i >= n - 1:
            out[i] = total / n
    return out


def _smoothed(values, n, alpha, seed_end):
    out = [None] * len(values)
    if seed_end >= len(values) or seed_end < n - 1:
        return out
    level = 0.0
    for i in range(seed_end - n + 1, seed_end + 1):
        level += values[i]
    level /= n
    out[seed_end] = level
    for i in range(seed_end + 1, len(values)):
        level = (values[i] - level) * alpha + level
        out[i] = level
    return out


def ema(values, n, seed_end=None):
    """EMA with alpha 2 / (n + 1), seeded with the mean of the n values ending at seed_end."""
    _require(values, "ema")
    return _smoothed(values, n, 2 / (n + 1), n - 1 if seed_end is None else seed_end)


def _strength(gain, loss):
    return None if gain + loss == 0 else (100 * gain) / (gain + loss)


def rsi(closes, n=14):
    """Wilder's RSI; the first value is at index n (after n changes)."""
    _require(closes, "rsi")
    out = [None] * len(closes)
    if len(closes) <= n:
        return out
    gain = 0.0
    loss = 0.0
    for i in range(1, n + 1):
        change = closes[i] - closes[i - 1]
        if change < 0:
            loss -= change
        else:
            gain += change
    gain /= n
    loss /= n
    out[n] = _strength(gain, loss)
    for i in range(n + 1, len(closes)):
        change = closes[i] - closes[i - 1]
        gain *= n - 1
        loss *= n - 1
        if change < 0:
            loss -= change
        else:
            gain += change
        gain /= n
        loss /= n
        out[i] = _strength(gain, loss)
    return out


def macd(closes, fast=12, slow=26, signal=9):
    """MACD (line, signal, histogram) with TA-Lib's seeding."""
    _require(closes, "macd")
    first = slow - 1
    slow_line = ema(closes, slow)
    fast_line = ema(closes, fast, first)
    line = [fast_line[i] - slow_line[i] if i >= first else None for i in range(len(closes))]
    tail = ema(line[first:], signal) if len(line) > first else []
    signal_line = [None] * min(first, len(line)) + tail
    hist = [
        None if v is None or signal_line[i] is None else v - signal_line[i]
        for i, v in enumerate(line)
    ]
    return line, signal_line, hist


def roc(closes, n=20):
    """Rate of change: 100 * (close / close n sessions earlier - 1)."""
    _require(closes, "roc")
    out = []
    for i, close in enumerate(closes):
        before = closes[i - n] if i >= n else None
        out.append((close / before - 1) * 100 if before is not None and before > 0 else None)
    return out


def _mean_of_defined(values, n):
    out = []
    for i in range(len(values)):
        if i < n - 1:
            out.append(None)
            continue
        window = values[i - n + 1 : i + 1]
        if any(v is None for v in window):
            out.append(None)
            continue
        total = 0.0
        for v in window:
            total += v
        out.append(total / n)
    return out


def stochastic(highs, lows, closes, n=14, smooth=3):
    """Slow stochastic (%K, %D): simple means, TA-Lib STOCH."""
    _require_range(highs, lows, closes, "stochastic")
    raw = []
    for i, close in enumerate(closes):
        if i < n - 1:
            raw.append(None)
            continue
        high = max(highs[i - n + 1 : i + 1])
        low = min(lows[i - n + 1 : i + 1])
        raw.append(None if high == low else ((close - low) / (high - low)) * 100)
    k = _mean_of_defined(raw, smooth)
    return k, _mean_of_defined(k, smooth)


def bollinger(closes, n=20, k=2):
    """Bollinger bands (upper, middle, lower, %B, bandwidth %) with the population deviation."""
    _require(closes, "bollinger")
    middle = sma(closes, n)
    width = []
    for i, mean in enumerate(middle):
        if mean is None:
            width.append(None)
            continue
        total = 0.0
        for close in closes[i - n + 1 : i + 1]:
            total += (close - mean) ** 2
        width.append(k * math.sqrt(total / n))
    upper = [None if m is None else m + width[i] for i, m in enumerate(middle)]
    lower = [None if m is None else m - width[i] for i, m in enumerate(middle)]
    pct_b = [
        None if width[i] is None or width[i] == 0 else (close - lower[i]) / (2 * width[i])
        for i, close in enumerate(closes)
    ]
    bandwidth = [
        None if m is None or m == 0 else ((2 * width[i]) / m) * 100 for i, m in enumerate(middle)
    ]
    return upper, middle, lower, pct_b, bandwidth


def _true_range(highs, lows, closes, i):
    prior = closes[i - 1]
    return max(highs[i] - lows[i], abs(highs[i] - prior), abs(lows[i] - prior))


def atr(highs, lows, closes, n=14):
    """Wilder's average true range, seeded with the mean of the first n true ranges."""
    _require_range(highs, lows, closes, "atr")
    out = [None] * len(closes)
    if len(closes) <= n:
        return out
    level = 0.0
    for i in range(1, n + 1):
        level += _true_range(highs, lows, closes, i)
    level /= n
    out[n] = level
    for i in range(n + 1, len(closes)):
        level = (level * (n - 1) + _true_range(highs, lows, closes, i)) / n
        out[i] = level
    return out


def adx(highs, lows, closes, n=14):
    """Wilder's directional movement (adx, plus_di, minus_di) with TA-Lib's seeding."""
    _require_range(highs, lows, closes, "adx")
    size = len(closes)
    plus = [None] * size
    minus = [None] * size
    index = [None] * size
    up = down = rng = indexes = level = 0.0
    for i in range(1, size):
        rise = highs[i] - highs[i - 1]
        fall = lows[i - 1] - lows[i]
        up_move = rise if rise > 0 and rise > fall else 0
        down_move = fall if fall > 0 and fall > rise else 0
        tr = _true_range(highs, lows, closes, i)
        if i < n:
            up += up_move
            down += down_move
            rng += tr
            continue
        up = up - up / n + up_move
        down = down - down / n + down_move
        rng = rng - rng / n + tr
        plus_di = 0 if rng == 0 else (100 * up) / rng
        minus_di = 0 if rng == 0 else (100 * down) / rng
        plus[i] = plus_di
        minus[i] = minus_di
        total = plus_di + minus_di
        spread = 0 if total == 0 else (100 * abs(plus_di - minus_di)) / total
        if i < 2 * n - 1:
            indexes += spread
        elif i == 2 * n - 1:
            level = (indexes + spread) / n
        else:
            level = (level * (n - 1) + spread) / n
        if i >= 2 * n - 1:
            index[i] = level
    return index, plus, minus


def _start_index(dates, from_date):
    for i, d in enumerate(dates):
        if d >= from_date:
            return i
    return len(dates)


def facts(dates, values, from_date):
    """Start, end, change, range with dates and the least-squares slope per session from from_date.

    Returns None when the line has no value from from_date on; slope is None with one value.
    """
    points = [
        (i, values[i])
        for i in range(_start_index(dates, from_date), len(values))
        if values[i] is not None
    ]
    if not points:
        return None
    first, last = points[0], points[-1]
    low = high = first
    for point in points:
        if point[1] < low[1]:
            low = point
        if point[1] > high[1]:
            high = point
    count = len(points)
    sum_i = sum_v = 0.0
    for i, v in points:
        sum_i += i
        sum_v += v
    mean_i = sum_i / count
    mean_v = sum_v / count
    spread = cross = 0.0
    for i, v in points:
        spread += (i - mean_i) ** 2
    for i, v in points:
        cross += (i - mean_i) * (v - mean_v)
    return {
        "start": first[1],
        "end": last[1],
        "change": last[1] - first[1],
        "min": low[1],
        "max": high[1],
        "min_date": dates[low[0]],
        "max_date": dates[high[0]],
        "slope": None if spread == 0 else cross / spread,
    }


def crossings(dates, a, b, from_date):
    """Sessions from from_date on where line a moved to the other side of b (a line or a level).

    A side is a session where both have a value and they differ; equal or missing sessions are skipped.
    Events are (date, "above"|"below"), newest first; since is the first session from from_date with
    both values; side is where a is at the end.
    """
    start = _start_index(dates, from_date)
    events = []
    since = None
    side = 0
    for i in range(len(a)):
        x = a[i]
        y = b if isinstance(b, (int, float)) else b[i]
        if x is None or y is None:
            continue
        if i >= start and since is None:
            since = dates[i]
        if x == y:
            continue
        now = 1 if x > y else -1
        if side != 0 and now != side and i >= start:
            events.append((dates[i], "above" if now > 0 else "below"))
        side = now
    events.reverse()
    return {
        "since": since,
        "side": "above" if side > 0 else "below" if side < 0 else None,
        "events": events,
    }
