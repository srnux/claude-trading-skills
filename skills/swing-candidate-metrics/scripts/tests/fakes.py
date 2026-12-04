"""Offline fakes for the swing-candidate-metrics tests: no network, made-up prices."""

from __future__ import annotations

import math
from datetime import date, timedelta

TODAY = date(2026, 12, 4)  # a Friday


def weekdays_back(end: date, n: int) -> list:
    """The last ``n`` weekdays up to and including ``end``, ascending."""
    out = []
    day = end
    while len(out) < n:
        if day.weekday() < 5:
            out.append(day)
        day -= timedelta(days=1)
    return list(reversed(out))


def make_rows(
    n: int = 300,
    base: float = 100.0,
    phase: float = 0.0,
    drift: float = 0.0005,
    volume: float = 1_000_000,
    last_volume: float | None = None,
    end: date = date(2026, 12, 3),
) -> list:
    """FMP-shaped daily rows, most recent first, with deterministic wiggly prices."""
    days = weekdays_back(end, n)
    rows = []
    close = base
    for i, day in enumerate(days):
        prev = close
        close = prev * (1 + drift + 0.012 * math.sin(i * 0.7 + phase))
        rows.append(
            {
                "date": day.isoformat(),
                "open": round(prev, 4),
                "high": round(max(prev, close) * 1.01, 4),
                "low": round(min(prev, close) * 0.99, 4),
                "close": round(close, 4),
                "adjClose": round(close, 4),
                "volume": volume,
            }
        )
    if last_volume is not None:
        rows[-1]["volume"] = last_volume
    return list(reversed(rows))


class FakeClient:
    """Stands in for the generated FMPClient: serves bars per (symbol, purpose)."""

    def __init__(self, series: dict, api_key: str = "fake"):
        self.series = series
        self.calls = []
        self.api_key = api_key
        self.last_route_notes: list = []
        self.last_route_source = None

    def get_historical_prices(self, symbol, days=365, purpose="levels"):
        self.calls.append((symbol, days, purpose))
        rows = self.series.get((symbol, purpose), self.series.get(symbol))
        if not rows:
            self.last_route_notes = ["alpaca: empty", "fmp: empty"]
            self.last_route_source = None
            return None
        self.last_route_source = "alpaca" if purpose == "levels" else "fmp"
        self.last_route_notes = ["tauric: not_configured"] if purpose == "returns" else []
        out = {"symbol": symbol, "historical": rows}
        if purpose == "returns":
            out["dataSource"] = "fmp"
            out["price_basis"] = "dividend_adjusted_adjclose"
        return out


class FakeTauric:
    """Stands in for TauricData: per-ticker calendar, analyst and profile answers."""

    def __init__(self, calendar=None, analyst=None, profile=None):
        self._calendar = calendar or {}
        self._analyst = analyst or {}
        self._profile = profile or {}
        self.calls = []

    def calendar(self, symbol):
        self.calls.append(("calendar", symbol))
        return self._calendar.get(symbol)

    def analyst(self, symbol):
        self.calls.append(("analyst", symbol))
        return self._analyst.get(symbol)

    def profile(self, symbol):
        self.calls.append(("profile", symbol))
        return self._profile.get(symbol)


class FakeFrame:
    """Just enough of a pandas DataFrame for the yfinance bar adapter."""

    def __init__(self, rows):
        self._rows = rows  # ascending, dicts with date/Open/High/Low/Close/Volume

    @property
    def empty(self):
        return not self._rows

    def iterrows(self):
        for row in self._rows:
            yield _Stamp(row["date"]), row


class _Stamp:
    def __init__(self, day: str):
        self._day = day

    def strftime(self, fmt):
        return self._day


class FakeYf:
    """Stands in for the yfinance module: Ticker(symbol).history(...) and .calendar."""

    def __init__(self, series: dict, calendars: dict | None = None):
        self.series = series
        self.calendars = calendars or {}

    def Ticker(self, symbol):  # noqa: N802 - mirrors the yfinance API
        outer = self

        class _T:
            calendar = outer.calendars.get(symbol)

            def history(self, period="2y", auto_adjust=True):
                rows = outer.series.get(symbol) or []
                asc = list(reversed(rows))
                return FakeFrame(
                    [
                        {
                            "date": r["date"],
                            "Open": r["open"],
                            "High": r["high"],
                            "Low": r["low"],
                            "Close": r["close"],
                            "Volume": r["volume"],
                        }
                        for r in asc
                    ]
                )

        return _T()
