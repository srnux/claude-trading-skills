"""Sources, call budget and config for the data-source eval runner.

Loads the vendored clients from skills/swing-candidate-metrics/scripts, wraps each in a
budget-counting proxy, and reads config/evals/data-source-evals.yaml. Keys come from the
environment (as the clients already do) and are never printed.
"""

from __future__ import annotations

import contextlib
import os
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

import yaml

REPO_ROOT = Path(__file__).resolve().parents[2]
VENDOR_DIR = REPO_ROOT / "skills" / "swing-candidate-metrics" / "scripts"
CONFIG_PATH = REPO_ROOT / "config" / "evals" / "data-source-evals.yaml"
FMP_ONLY_ROUTES = "bars_levels=fmp;bars_returns=fmp;quotes=fmp"
LATEST_TRADES_URL = "https://data.alpaca.markets/v2/stocks/trades/latest"
# Tauric error kinds that mean "Tauric does not have this": counted as a miss against Tauric.
# Every other kind (outage, rate limit, quota, key) says nothing about coverage: not checked.
TAURIC_MISS_KINDS = frozenset({"unsupported", "invalid", "no_data"})


class BudgetExhausted(Exception):
    """The call budget for this run is used up."""


class CallBudget:
    def __init__(self, max_calls: int):
        self.max_calls = max_calls
        self._used = 0

    def spend(self, n: int = 1) -> None:
        if self._used + n > self.max_calls:
            raise BudgetExhausted(f"call budget of {self.max_calls} reached")
        self._used += n

    @property
    def used(self) -> int:
        return self._used

    @property
    def remaining(self) -> int:
        return self.max_calls - self._used


class _BudgetProxy:
    """Forwards attribute access; each method called through it spends 1 budget unit."""

    def __init__(self, target: Any, budget: CallBudget):
        object.__setattr__(self, "_target", target)
        object.__setattr__(self, "_budget", budget)

    def __getattr__(self, name: str) -> Any:
        value = getattr(self._target, name)
        if not callable(value):
            return value
        budget = self._budget

        def call(*args: Any, **kwargs: Any) -> Any:
            budget.spend(1)
            return value(*args, **kwargs)

        return call


@dataclass
class Sources:
    tauric: Any = None
    alpaca: Any = None
    fmp: Any = None
    yfinance: Any = None
    latest_trades: Callable[[list[str]], dict[str, dict]] | None = None
    event_odds: Any = None
    notes: list[str] = field(default_factory=list)


@contextlib.contextmanager
def fmp_only():
    """Force FMP-only routing (FMPClient re-reads MARKET_DATA_ROUTES on each fetch)."""
    old = os.environ.get("MARKET_DATA_ROUTES")
    os.environ["MARKET_DATA_ROUTES"] = FMP_ONLY_ROUTES
    try:
        yield
    finally:
        if old is None:
            os.environ.pop("MARKET_DATA_ROUTES", None)
        else:
            os.environ["MARKET_DATA_ROUTES"] = old


class _FmpOnlyProxy(_BudgetProxy):
    """Budget proxy that runs every FMP call under fmp_only()."""

    def __getattr__(self, name: str) -> Any:
        call = super().__getattr__(name)
        if not callable(call) or not callable(getattr(self._target, name)):
            return call

        def wrapped(*args: Any, **kwargs: Any) -> Any:
            with fmp_only():
                return call(*args, **kwargs)

        return wrapped


def _scrub(text: str, secrets: list[str]) -> str:
    for s in secrets:
        if s:
            text = text.replace(s, "***")
    return text


def _default_http_get(url: str, headers: dict, timeout: float) -> dict:
    import requests

    resp = requests.get(url, headers=headers, timeout=timeout)
    resp.raise_for_status()
    return resp.json()


def alpaca_latest_trades(symbols: list[str], http_get: Callable | None = None) -> dict[str, dict]:
    """Latest trade per symbol from Alpaca: {sym: {"price": float, "time": iso-str}}."""
    key_id = (os.getenv("ALPACA_API_KEY") or "").strip()
    secret = (os.getenv("ALPACA_SECRET_KEY") or "").strip()
    feed = (os.getenv("ALPACA_DATA_FEED") or "sip").strip().lower()
    headers = {"APCA-API-KEY-ID": key_id, "APCA-API-SECRET-KEY": secret}
    getter = http_get or _default_http_get
    data = None
    for attempt in range(2):
        url = f"{LATEST_TRADES_URL}?symbols={','.join(symbols)}&feed={feed}"
        try:
            data = getter(url, headers, 30)
            break
        except Exception as exc:  # noqa: BLE001 - re-raised with keys removed
            status = getattr(getattr(exc, "response", None), "status_code", None)
            if status == 403 and feed != "iex" and attempt == 0:
                feed = "iex"  # as _alpaca_data.py does: a plan without sip gets one retry on iex
                continue
            raise RuntimeError(
                f"alpaca latest trades failed: {_scrub(str(exc), [key_id, secret])}"
            ) from None
    out: dict[str, dict] = {}
    for sym, trade in (data.get("trades") or {}).items():
        out[sym] = {"price": float(trade["p"]), "time": trade["t"]}
    return out


def _yf_history(symbol: str, start: str):
    import yfinance

    return yfinance.Ticker(symbol).history(start=start, auto_adjust=False, actions=False)


class YFinanceReference:
    """Daily bars from Yahoo Finance in the FMP history shape, for the E1 reference.

    ``close`` is Yahoo's split-adjusted close, ``adjClose`` its split- and dividend-adjusted
    close; rows are stamped ``dataSource: "yfinance"``. Free, no key.
    """

    def __init__(self, history: Callable | None = None):
        self._history = history or _yf_history

    def get_historical_prices(self, symbol: str, days: int, purpose: str = "returns") -> dict:
        from datetime import date, timedelta

        start = (date.today() - timedelta(days=int(days * 1.6) + 10)).isoformat()
        frame = self._history(symbol.replace(".", "-"), start)
        out: list[dict] = []
        if frame is not None:
            for ts, row in frame.iterrows():
                close, adj, vol = row.get("Close"), row.get("Adj Close"), row.get("Volume")
                if close is None or close != close:  # None or NaN
                    continue
                out.append(
                    {
                        "date": ts.strftime("%Y-%m-%d"),
                        "close": float(close),
                        "adjClose": None if adj is None or adj != adj else float(adj),
                        "volume": None if vol is None or vol != vol else int(vol),
                        "dataSource": "yfinance",
                    }
                )
        return {"symbol": symbol, "historical": out[-days:], "dataSource": "yfinance"}


def build_sources(budget: CallBudget) -> Sources:
    """Build the budget-counted clients; a missing key gives None plus a note."""
    if str(VENDOR_DIR) not in sys.path:
        sys.path.insert(0, str(VENDOR_DIR))
    src = Sources()

    import _tauric_data

    tauric = _tauric_data.TauricData.from_env()
    if tauric is None:
        src.notes.append("tauric: not configured")
    else:
        src.tauric = _BudgetProxy(tauric, budget)

    import _alpaca_data

    saved = os.environ.pop("MARKET_DATA_SOURCE", None)  # from_env returns None when it is "fmp"
    try:
        alpaca = _alpaca_data.AlpacaDailyBars.from_env()
    finally:
        if saved is not None:
            os.environ["MARKET_DATA_SOURCE"] = saved
    if alpaca is None:
        src.notes.append("alpaca: not configured")
    else:
        src.alpaca = _BudgetProxy(alpaca, budget)

        def latest(symbols: list[str]) -> dict[str, dict]:
            budget.spend(1)
            return alpaca_latest_trades(symbols)

        src.latest_trades = latest

    fmp = None
    if (os.getenv("FMP_API_KEY") or "").strip():
        import fmp_client

        with fmp_only():
            fmp = fmp_client.FMPClient()
    if fmp is None:
        src.notes.append("fmp: not configured")
    else:
        src.fmp = _FmpOnlyProxy(fmp, budget)

    try:
        import yfinance  # noqa: F401

        src.yfinance = _BudgetProxy(YFinanceReference(), budget)
    except ImportError:
        src.notes.append("yfinance: not installed")

    try:
        import _event_odds

        src.event_odds = _event_odds
    except ImportError:
        src.notes.append("event_odds: unavailable")
    return src


def load_config(path: str | None = None) -> dict:
    with open(path or CONFIG_PATH, encoding="utf-8") as fh:
        return yaml.safe_load(fh)


CONSTITUENTS_CSV_URL = (
    "https://raw.githubusercontent.com/datasets/s-and-p-500-companies/main/data/constituents.csv"
)


def _default_text_get(url: str, headers: dict, timeout: float) -> str:
    import requests

    resp = requests.get(url, headers=headers, timeout=timeout)
    resp.raise_for_status()
    return resp.text


def sp500_constituents(http_get: Callable | None = None) -> list[dict]:
    """S&P 500 list from the public GitHub dataset: [{symbol, name, sector}].

    ``http_get(url, headers, timeout)`` returns the CSV text (same call shape as the other
    helpers here). Class symbols use dashes (BRK-B), as the vendored clients do.
    """
    import csv
    import io

    text = (http_get or _default_text_get)(CONSTITUENTS_CSV_URL, {}, 30)
    return [
        {
            "symbol": row["Symbol"].replace(".", "-"),
            "name": row.get("Security", ""),
            "sector": row.get("GICS Sector", ""),
        }
        for row in csv.DictReader(io.StringIO(text))
        if row.get("Symbol")
    ]
