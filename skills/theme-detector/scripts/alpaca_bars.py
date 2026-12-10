"""Alpaca daily bars for the theme detector (US stocks and ETFs).

One request carries up to 100 symbols, so a full theme run (~30 ETFs, ~90
stocks, one year of bars) takes about 3 requests against a 200 requests/minute
limit. Frames come back in yfinance's single-ticker shape (Open/High/Low/Close/
Volume columns, oldest-first DatetimeIndex) so the scanner computes RSI,
52-week distances and volume ratios the same way for both sources.

Only the consolidated ``sip`` feed is used. Unlike the shared ``_alpaca_data``
client there is deliberately no ``iex`` retry: IEX volume is a single
exchange's share (about 3% of the tape), which would distort the 20/60-day
volume ratio. A refused or failed request means "no Alpaca data" and the
scanner falls back to yfinance.

Enabled when ALPACA_API_KEY and ALPACA_SECRET_KEY are set;
MARKET_DATA_SOURCE=fmp turns it off (yfinance only).
"""

from __future__ import annotations

import os
import re
import sys
from datetime import date, datetime, time, timedelta, timezone
from typing import Any, Callable

import pandas as pd

try:
    import requests
except ImportError:  # pragma: no cover - requests is a declared dependency
    requests = None

BARS_URL = "https://data.alpaca.markets/v2/stocks/bars"
FEED = "sip"
SYMBOLS_PER_REQUEST = 100
LOOKBACK_DAYS = 370  # same calendar window as the yfinance 1y download
# Free plans refuse sip bars newer than 15 minutes ("recent SIP data", 403).
SIP_DELAY = timedelta(minutes=16)
_US_SYMBOL_RE = re.compile(r"^[A-Z]{1,5}(?:[.-][A-Z])?$")
_COLUMNS = {"o": "Open", "h": "High", "l": "Low", "c": "Close", "v": "Volume"}


def is_us_equity_symbol(symbol: str) -> bool:
    """True for symbols Alpaca can serve (US equities and ETFs)."""
    return bool(symbol) and bool(_US_SYMBOL_RE.match(symbol))


class AlpacaBars:
    """Batched Alpaca daily bars, returned as yfinance-shaped DataFrames."""

    def __init__(
        self,
        key_id: str,
        secret: str,
        as_of_date: date | None = None,
        timeout: int = 30,
    ):
        self._headers = {"APCA-API-KEY-ID": key_id, "APCA-API-SECRET-KEY": secret}
        self._as_of_date = as_of_date
        self._timeout = timeout
        self._cache: dict[str, pd.DataFrame | None] = {}
        self._http_get: Callable[[str, dict], Any] = self._default_get
        self._disabled = False
        self.calls_made = 0

    @classmethod
    def from_env(cls, as_of_date: date | None = None) -> AlpacaBars | None:
        if os.getenv("MARKET_DATA_SOURCE", "").strip().lower() == "fmp":
            return None
        key_id = (os.getenv("ALPACA_API_KEY") or "").strip()
        secret = (os.getenv("ALPACA_SECRET_KEY") or "").strip()
        if not key_id or not secret or requests is None:
            return None
        return cls(key_id, secret, as_of_date=as_of_date)

    def _default_get(self, url: str, params: dict):
        return requests.get(url, headers=self._headers, params=params, timeout=self._timeout)

    def _request(self, params: dict) -> dict[str, list[dict]]:
        """All pages of one request. Raises on any non-200 response."""
        out: dict[str, list[dict]] = {}
        params = dict(params)
        while True:
            self.calls_made += 1
            resp = self._http_get(BARS_URL, params)
            if resp.status_code != 200:
                raise RuntimeError(f"HTTP {resp.status_code} on feed={FEED}: {resp.text[:200]}")
            payload = resp.json() or {}
            for sym, bars in (payload.get("bars") or {}).items():
                out.setdefault(sym, []).extend(bars or [])
            token = payload.get("next_page_token")
            if not token:
                return out
            params["page_token"] = token

    def _end_timestamp(self) -> str:
        """Request end: the as-of day's close at the latest, never newer than
        SIP_DELAY ago (theme_detector passes today's date on live runs)."""
        end = datetime.now(timezone.utc) - SIP_DELAY
        if self._as_of_date is not None:
            day_after = datetime.combine(
                self._as_of_date + timedelta(days=1), time(0), tzinfo=timezone.utc
            )
            end = min(end, day_after)
        return end.isoformat(timespec="seconds")

    def _to_frame(self, bars: list[dict]) -> pd.DataFrame | None:
        rows = [b for b in bars if all(k in b for k in ("t", *_COLUMNS))]
        if not rows:
            return None
        frame = pd.DataFrame(
            {name: [float(b[k]) for b in rows] for k, name in _COLUMNS.items()},
            index=pd.DatetimeIndex([str(b["t"])[:10] for b in rows]),
        ).sort_index()
        frame = frame[~frame.index.duplicated(keep="last")]
        if self._as_of_date is not None:
            frame = frame[frame.index.date <= self._as_of_date]
        return frame if not frame.empty else None

    def daily_frames(self, symbols: list[str]) -> dict[str, pd.DataFrame]:
        """About one year of daily bars per covered symbol; absent = not covered."""
        wanted: dict[str, list[str]] = {}
        for sym in dict.fromkeys(symbols) if not self._disabled else ():
            if sym not in self._cache and is_us_equity_symbol(sym):
                wanted.setdefault(sym.replace("-", "."), []).append(sym)

        if wanted:
            end_date = self._as_of_date
            start = ((end_date or date.today()) - timedelta(days=LOOKBACK_DAYS)).isoformat()
            end = self._end_timestamp()
            names = list(wanted)
            for i in range(0, len(names), SYMBOLS_PER_REQUEST):
                chunk = names[i : i + SYMBOLS_PER_REQUEST]
                params = {
                    "symbols": ",".join(chunk),
                    "timeframe": "1Day",
                    "start": start,
                    "adjustment": "split",
                    "feed": FEED,
                    "limit": 10000,
                    "end": end,
                }
                try:
                    data = self._request(params)
                except Exception as exc:  # network, auth, plan: yfinance takes over
                    print(
                        f"WARNING: Alpaca bars unavailable ({exc}); using yfinance", file=sys.stderr
                    )
                    self._disabled = True  # one refusal is enough for this run
                    break
                for alp_sym in chunk:
                    frame = self._to_frame(data.get(alp_sym, []))
                    for requested in wanted[alp_sym]:
                        self._cache[requested] = frame

        return {s: self._cache[s] for s in symbols if self._cache.get(s) is not None}
