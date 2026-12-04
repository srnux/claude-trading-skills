"""Bars and quotes in the generated FMP clients go through the per-capability router.

The tests load the generated vcp-screener client (and, where noted, every generated client)
and replace each source with a fake: no network. ``purpose="levels"`` maps to the
``bars_levels`` chain (alpaca -> fmp -> tauric) and ``purpose="returns"`` to ``bars_returns``
(tauric -> fmp -> alpaca). Quotes walk tauric -> alpaca -> fmp, and each source is asked only
for the symbols the sources before it could not answer.
"""

from __future__ import annotations

import importlib.util
import pathlib
import sys

import pytest

REPO_ROOT = pathlib.Path(__file__).resolve().parents[2]
VCP_CLIENT = REPO_ROOT / "skills" / "vcp-screener" / "scripts" / "fmp_client.py"

BAR_CLIENTS = [
    "skills/vcp-screener/scripts/fmp_client.py",
    "skills/parabolic-short-trade-planner/scripts/fmp_client.py",
    "skills/ftd-detector/scripts/fmp_client.py",
    "skills/pead-screener/scripts/fmp_client.py",
    "skills/earnings-trade-analyzer/scripts/fmp_client.py",
    "skills/value-dividend-screener/scripts/fmp_client.py",
    "skills/canslim-screener/scripts/fmp_client.py",
    "skills/macro-regime-detector/scripts/fmp_client.py",
    "skills/market-top-detector/scripts/fmp_client.py",
]
QUOTE_CLIENTS = [
    "skills/vcp-screener/scripts/fmp_client.py",
    "skills/ftd-detector/scripts/fmp_client.py",
    "skills/canslim-screener/scripts/fmp_client.py",
    "skills/market-top-detector/scripts/fmp_client.py",
]
GARP_CLIENT = "skills/us-undervalued-growth-screener/scripts/fmp_client.py"

SPLIT_ROWS = [
    {"date": "2026-12-03", "open": 1, "high": 2, "low": 0.5, "close": 100.0, "adjClose": 100.0,
     "volume": 10},
]  # fmt: skip
FMP_ROWS = [
    {"date": "2026-12-03", "open": 1, "high": 2, "low": 0.5, "close": 100.0, "adjClose": 98.0,
     "volume": 10},
]  # fmt: skip
TAURIC_ROWS = [
    {"date": "2026-12-03", "open": 1, "high": 2, "low": 0.5, "close": 97.5, "adjClose": 97.5,
     "volume": 10, "dataSource": "tauric"},
]  # fmt: skip


def _stamped(rows, source, basis):
    return [dict(r, dataSource=source, price_basis=basis) for r in rows]


TAURIC_RETURNS = _stamped(TAURIC_ROWS, "tauric", "split_dividend_adjusted")
FMP_RETURNS = _stamped(FMP_ROWS, "fmp", "dividend_adjusted_adjclose")
ALPACA_RETURNS = _stamped(SPLIT_ROWS, "alpaca", "split_only")


def _load(path: pathlib.Path, name: str):
    sys.modules.pop(name, None)
    for shared in ("_fmp_compat", "_alpaca_data", "_tauric_data", "_data_routes"):
        sys.modules.pop(shared, None)
    sys.path.insert(0, str(path.parent))
    try:
        spec = importlib.util.spec_from_file_location(name, str(path))
        module = importlib.util.module_from_spec(spec)
        sys.modules[name] = module
        spec.loader.exec_module(module)
        return module
    finally:
        sys.path.remove(str(path.parent))


class KindError(Exception):
    def __init__(self, kind):
        super().__init__(kind)
        self.kind = kind


class FakeAlpaca:
    def __init__(self, bars=None):
        self.bars = bars or {}
        self.calls = []

    def daily_bars(self, symbols, days):
        self.calls.append(("daily_bars", list(symbols), days))
        return {s: self.bars[s][:days] for s in symbols if s in self.bars}

    def quotes(self, symbols):
        self.calls.append(("quotes", list(symbols)))
        return {
            s: {"symbol": s, "price": self.bars[s][0]["close"], "dataSource": "alpaca"}
            for s in symbols
            if s in self.bars
        }


class FakeTauric:
    def __init__(self, bars=None, quotes=None, quote_error=None, provisional=()):
        self.bars = bars or {}
        self.quote_map = quotes or {}
        self.quote_error = quote_error
        self.provisional = list(provisional)
        self.calls = []

    def daily_bars(self, symbol, days):
        self.calls.append(("daily_bars", symbol, days))
        rows = self.bars.get(symbol)
        if not rows:
            return None
        return {
            "rows": rows[:days],
            "price_basis": "split_dividend_adjusted",
            "provisional_dates": self.provisional,
            "missing_sessions": 0,
            "complete": True,
        }

    def quotes(self, symbols):
        self.calls.append(("quotes", list(symbols)))
        if self.quote_error:
            raise KindError(self.quote_error)
        return {s: dict(self.quote_map[s], symbol=s) for s in symbols if s in self.quote_map}


@pytest.fixture
def env(monkeypatch):
    monkeypatch.setenv("ALPACA_API_KEY", "k")  # pragma: allowlist secret
    monkeypatch.setenv("ALPACA_SECRET_KEY", "s")  # pragma: allowlist secret
    monkeypatch.setenv("FMP_API_KEY", "test_key")  # pragma: allowlist secret
    monkeypatch.delenv("MARKET_DATA_SOURCE", raising=False)
    monkeypatch.delenv("MARKET_DATA_ROUTES", raising=False)
    monkeypatch.delenv("TAURIC_API_KEY", raising=False)


def _client(rel_path=None, **kw):
    path = REPO_ROOT / rel_path if rel_path else VCP_CLIENT
    mod = _load(path, "_route_client_" + path.parent.parent.name.replace("-", "_"))
    client = mod.FMPClient(api_key="test_key", **kw)  # pragma: allowlist secret
    if hasattr(client, "RATE_LIMIT_DELAY"):
        client.RATE_LIMIT_DELAY = 0
    return client


def _unwrap(result):
    return result["historical"] if isinstance(result, dict) else result


def _no_yfinance(client, monkeypatch):
    for name in ("_get_from_yfinance", "_get_hist_from_yfinance", "_get_quote_from_yfinance"):
        if hasattr(client, name):
            monkeypatch.setattr(client, name, lambda *a, **k: None)


class FakeFmp:
    """Records FMP history/quote requests made through ``_request_with_fallback``."""

    def __init__(self, history=None, quotes=None):
        self.history = history or {}
        self.quote_map = quotes or {}
        self.calls = []

    def __call__(self, endpoint_key, symbols_str, extra_params=None):
        self.calls.append((endpoint_key, symbols_str, extra_params))
        if endpoint_key == "historical":
            rows = self.history.get(symbols_str)
            return {"symbol": symbols_str, "historical": rows} if rows else None
        rows = [self.quote_map[s] for s in symbols_str.split(",") if s in self.quote_map]
        return rows or None


class _Resp:
    def __init__(self, status, payload):
        self.status_code = status
        self._payload = payload
        self.text = str(payload)

    def json(self):
        return self._payload


# --- no Tauric key: behaviour is today's ------------------------------------------------


def test_no_tauric_key_behaviour_identical(env, monkeypatch, capsys):
    client = _client()
    assert client._tauric is None
    alpaca = FakeAlpaca({"AAPL": SPLIT_ROWS, "MSFT": SPLIT_ROWS})
    client._alpaca = alpaca
    fmp = FakeFmp(history={"RHM.DE": FMP_ROWS}, quotes={"RHM.DE": {"symbol": "RHM.DE", "price": 9}})
    monkeypatch.setattr(client, "_request_with_fallback", fmp)

    # Alpaca serves US bars; the cache key is today's.
    assert client.get_historical_prices("AAPL", days=5) == {
        "symbol": "AAPL",
        "historical": SPLIT_ROWS,
    }
    assert "prices_AAPL_5" in client.cache
    # Non-US: Alpaca is asked (it skips the symbol), then FMP, exactly as before.
    assert client.get_historical_prices("RHM.DE", days=5) == {
        "symbol": "RHM.DE",
        "historical": FMP_ROWS,
    }
    assert client.cache["prices_RHM.DE_5"]["historical"] == FMP_ROWS
    assert alpaca.calls == [("daily_bars", ["AAPL"], 5), ("daily_bars", ["RHM.DE"], 5)]
    assert fmp.calls == [("historical", "RHM.DE", {"timeseries": 5})]

    # Quotes: Alpaca gets the whole list, FMP gets only what Alpaca missed.
    alpaca.calls.clear()
    rows = client.get_quote("AAPL,RHM.DE,MSFT")
    assert [r["symbol"] for r in rows] == ["AAPL", "MSFT", "RHM.DE"]
    assert alpaca.calls == [("quotes", ["AAPL", "RHM.DE", "MSFT"])]
    assert fmp.calls[-1] == ("quote", "RHM.DE", None)
    batch = client.get_batch_quotes(["AAPL", "RHM.DE"])
    assert list(batch) == ["AAPL", "RHM.DE"]

    # Routing notes never reach stderr.
    out = capsys.readouterr()
    assert out.err == ""
    assert out.out == ""


def test_no_tauric_key_stderr_only_has_existing_fmp_lines(env, monkeypatch, capsys):
    monkeypatch.delenv("ALPACA_API_KEY", raising=False)
    client = _client()
    assert client._alpaca is None and client._tauric is None
    urls = []

    def fake_get(url, params=None, timeout=None):
        urls.append(url)
        return _Resp(404, {"error": "not found"})

    monkeypatch.setattr(client.session, "get", fake_get)
    assert client.get_historical_prices("AAPL", days=5) is None
    assert "prices_AAPL_5" not in client.cache
    assert urls == [
        "https://financialmodelingprep.com/stable/historical-price-eod/full",
        "https://financialmodelingprep.com/api/v3/historical-price-full/AAPL",
    ]
    err = capsys.readouterr().err.splitlines()
    assert err == [
        "WARN: https://financialmodelingprep.com/stable/historical-price-eod/full failed "
        "(HTTP 404 - {'error': 'not found'}); falling back to next endpoint",
        "ERROR: API request failed: HTTP 404 - {'error': 'not found'}",
    ]
    assert "tauric: not_configured" in client.last_route_notes


# --- price basis --------------------------------------------------------------------------


def test_levels_never_uses_dividend_adjusted_when_split_only_available(env, monkeypatch):
    client = _client()
    tauric = FakeTauric(bars={"AAPL": TAURIC_ROWS, "MSFT": TAURIC_ROWS})
    client._tauric = tauric
    client._alpaca = FakeAlpaca({"AAPL": SPLIT_ROWS})
    fmp = FakeFmp(history={"MSFT": FMP_ROWS})
    monkeypatch.setattr(client, "_request_with_fallback", fmp)

    assert _unwrap(client.get_historical_prices("AAPL", days=5)) == SPLIT_ROWS
    assert _unwrap(client.get_historical_prices("MSFT", days=5, purpose="levels")) == FMP_ROWS
    assert tauric.calls == []
    assert _unwrap(client.get_historical_prices("AAPL", days=5)) == SPLIT_ROWS


def test_levels_uses_tauric_only_after_alpaca_and_fmp_fail(env, monkeypatch):
    client = _client()
    client._tauric = FakeTauric(bars={"AAPL": TAURIC_ROWS})
    client._alpaca = FakeAlpaca({})
    monkeypatch.setattr(client, "_request_with_fallback", FakeFmp())
    data = client.get_historical_prices("AAPL", days=5)
    assert data["historical"] == TAURIC_ROWS
    assert all(r["dataSource"] == "tauric" for r in data["historical"])
    assert data["price_basis"] == "split_dividend_adjusted"
    assert client.last_route_notes[:2] == ["alpaca: empty", "fmp: empty"]


def test_returns_prefers_tauric_adjusted(env, monkeypatch):
    client = _client()
    tauric = FakeTauric(bars={"AAPL": TAURIC_ROWS})
    client._tauric = tauric
    alpaca = FakeAlpaca({"AAPL": SPLIT_ROWS})
    client._alpaca = alpaca
    monkeypatch.setattr(
        client, "_request_with_fallback", lambda *a, **k: pytest.fail("FMP must not be called")
    )
    data = client.get_historical_prices("AAPL", days=5, purpose="returns")
    assert data["historical"] == TAURIC_RETURNS
    assert data["dataSource"] == "tauric"
    assert data["price_basis"] == "split_dividend_adjusted"
    assert client.last_route_source == "tauric"
    assert alpaca.calls == []
    assert "prices_AAPL_5_returns" in client.cache
    # Levels for the same symbol and window is a different cache entry and a split-only source.
    assert _unwrap(client.get_historical_prices("AAPL", days=5)) == SPLIT_ROWS
    assert client.last_route_source == "alpaca"
    assert tauric.calls == [("daily_bars", "AAPL", 5)]


def test_returns_falls_back_to_fmp_adjclose_without_tauric(env, monkeypatch):
    client = _client()
    alpaca = FakeAlpaca({"AAPL": SPLIT_ROWS})
    client._alpaca = alpaca
    monkeypatch.setattr(client, "_request_with_fallback", FakeFmp(history={"AAPL": FMP_ROWS}))
    assert _unwrap(client.get_historical_prices("AAPL", days=5, purpose="returns")) == FMP_RETURNS
    assert alpaca.calls == []
    assert client.last_route_notes == ["tauric: not_configured"]
    assert client.last_route_source == "fmp"


def test_invalid_purpose_raises(env):
    client = _client()
    with pytest.raises(ValueError):
        client.get_historical_prices("AAPL", days=5, purpose="levelz")


@pytest.mark.parametrize("rel_path", BAR_CLIENTS)
def test_every_client_routes_bars_by_purpose(rel_path, env, monkeypatch):
    client = _client(rel_path)
    assert client._tauric is None
    tauric = FakeTauric(bars={"AAPL": TAURIC_ROWS})
    client._tauric = tauric
    client._alpaca = FakeAlpaca({"AAPL": SPLIT_ROWS})
    monkeypatch.setattr(
        client, "_rate_limited_get", lambda *a, **k: pytest.fail("FMP must not be called")
    )
    _no_yfinance(client, monkeypatch)
    assert _unwrap(client.get_historical_prices("AAPL", days=5)) == SPLIT_ROWS
    assert client.last_route_source == "alpaca"
    assert tauric.calls == []
    got = _unwrap(client.get_historical_prices("AAPL", days=5, purpose="returns"))
    assert got == TAURIC_RETURNS
    assert client.last_route_source == "tauric"
    with pytest.raises(ValueError):
        client.get_historical_prices("AAPL", days=5, purpose="bogus")


@pytest.mark.parametrize("rel_path", BAR_CLIENTS)
def test_every_client_returns_from_fmp_says_use_adjclose(rel_path, env, monkeypatch):
    client = _client(rel_path)
    alpaca = FakeAlpaca({"AAPL": SPLIT_ROWS})
    client._alpaca = alpaca
    monkeypatch.setattr(client, "_request_with_fallback", FakeFmp(history={"AAPL": FMP_ROWS}))
    _no_yfinance(client, monkeypatch)
    data = client.get_historical_prices("AAPL", days=5, purpose="returns")
    assert _unwrap(data) == FMP_RETURNS
    if isinstance(data, dict):
        assert data["dataSource"] == "fmp"
        assert data["price_basis"] == "dividend_adjusted_adjclose"
    assert client.last_route_source == "fmp"
    assert alpaca.calls == []


@pytest.mark.parametrize("rel_path", BAR_CLIENTS)
def test_every_client_returns_from_alpaca_last_is_marked_split_only(rel_path, env, monkeypatch):
    client = _client(rel_path)
    client._tauric = FakeTauric()  # configured, but has nothing for the symbol
    client._alpaca = FakeAlpaca({"AAPL": SPLIT_ROWS})
    monkeypatch.setattr(client, "_request_with_fallback", FakeFmp())
    _no_yfinance(client, monkeypatch)
    data = client.get_historical_prices("AAPL", days=5, purpose="returns")
    assert _unwrap(data) == ALPACA_RETURNS
    if isinstance(data, dict):
        assert data["dataSource"] == "alpaca"
        assert data["price_basis"] == "split_only"
    assert client.last_route_source == "alpaca"
    assert client.last_route_notes[:2] == ["tauric: empty", "fmp: empty"]
    # Levels rows for the same symbol stay exactly as today: no stamp, and the Alpaca
    # rows the stamp copied from are not mutated.
    assert _unwrap(client.get_historical_prices("AAPL", days=5)) == SPLIT_ROWS
    assert SPLIT_ROWS[0].get("dataSource") is None
    assert client.last_route_source == "alpaca"


def test_returns_from_yfinance_fallback_is_stamped(env, monkeypatch):
    client = _client("skills/macro-regime-detector/scripts/fmp_client.py")
    client._alpaca = None
    monkeypatch.setattr(client, "_request_with_fallback", FakeFmp())
    monkeypatch.setattr(
        client, "_get_from_yfinance", lambda s, d: {"symbol": s, "historical": list(SPLIT_ROWS)}
    )
    data = client.get_historical_prices("XLK", days=5, purpose="returns")
    assert data["price_basis"] == "split_dividend_adjusted"
    assert data["historical"][0]["dataSource"] == "yfinance"
    assert client.last_route_source == "yfinance"
    levels = client.get_historical_prices("XLK", days=5)
    assert levels["historical"] == SPLIT_ROWS
    assert "price_basis" not in levels


def test_garp_returns_from_fmp_and_alpaca_are_stamped(env, monkeypatch, tmp_path):
    client = _client(GARP_CLIENT, cache_path=tmp_path / "c.sqlite3")

    class _Alpaca:
        def daily_bars_between(self, symbol, from_date, to_date):
            return list(SPLIT_ROWS)

    client._alpaca = _Alpaca()
    monkeypatch.setattr(client, "_stable_then_v3", lambda *a, **k: list(FMP_ROWS))
    kw = {"from_date": "2026-12-01", "to_date": "2026-12-03", "purpose": "returns"}
    assert client.get_historical_prices("AAPL", **kw) == FMP_RETURNS
    assert client.last_route_source == "fmp"
    monkeypatch.setattr(client, "_stable_then_v3", lambda *a, **k: [])
    assert client.get_historical_prices("AAPL", **kw) == ALPACA_RETURNS
    assert client.last_route_source == "alpaca"


@pytest.mark.parametrize("rel_path", BAR_CLIENTS)
def test_every_client_skips_tauric_for_non_us_bars(rel_path, env, monkeypatch):
    client = _client(rel_path)
    tauric = FakeTauric(bars={"RHM.DE": TAURIC_ROWS})
    client._tauric = tauric
    client._alpaca = FakeAlpaca({})
    monkeypatch.setattr(client, "_rate_limited_get", lambda *a, **k: None)
    _no_yfinance(client, monkeypatch)
    assert client.get_historical_prices("RHM.DE", days=5, purpose="returns") is None
    assert tauric.calls == []
    assert "tauric: skipped (non-US symbol)" in client.last_route_notes


def test_garp_history_routes_by_purpose(env, monkeypatch, tmp_path):
    client = _client(GARP_CLIENT, cache_path=tmp_path / "c.sqlite3")
    assert client._tauric is None
    tauric = FakeTauric(bars={"AAPL": TAURIC_ROWS})
    client._tauric = tauric

    class _Alpaca:
        def daily_bars_between(self, symbol, from_date, to_date):
            return list(SPLIT_ROWS) if symbol == "AAPL" else None

    client._alpaca = _Alpaca()
    monkeypatch.setattr(
        client, "_stable_then_v3", lambda *a, **k: pytest.fail("FMP must not be called")
    )
    rows = client.get_historical_prices("AAPL", from_date="2026-12-01", to_date="2026-12-03")
    assert rows == SPLIT_ROWS
    assert client.last_route_source == "alpaca"
    assert tauric.calls == []
    rows = client.get_historical_prices(
        "AAPL", from_date="2026-12-01", to_date="2026-12-03", purpose="returns"
    )
    assert rows == _stamped(TAURIC_ROWS, "tauric", "split_dividend_adjusted")
    assert client.last_route_source == "tauric"
    with pytest.raises(ValueError):
        client.get_historical_prices("AAPL", from_date="2026-12-01", to_date="2026-12-03",
                                     purpose="x")  # fmt: skip


# --- quotes ---------------------------------------------------------------------------------


def test_quotes_tauric_first_then_alpaca_for_missing(env, monkeypatch):
    client = _client()
    tauric = FakeTauric(quotes={"AAPL": {"price": 101, "marketCap": 3e12, "dataSource": "tauric"}})
    client._tauric = tauric
    alpaca = FakeAlpaca({"AAPL": SPLIT_ROWS, "MSFT": SPLIT_ROWS})
    client._alpaca = alpaca
    fmp = FakeFmp(quotes={"RHM.DE": {"symbol": "RHM.DE", "price": 9}})
    monkeypatch.setattr(client, "_request_with_fallback", fmp)

    rows = client.get_quote("AAPL,MSFT,RHM.DE")
    by_symbol = {r["symbol"]: r for r in rows}
    assert by_symbol["AAPL"]["dataSource"] == "tauric"
    assert by_symbol["MSFT"]["dataSource"] == "alpaca"
    assert by_symbol["RHM.DE"]["price"] == 9
    # Non-US symbols never go to Tauric; each source gets only what is still missing.
    assert tauric.calls == [("quotes", ["AAPL", "MSFT"])]
    assert alpaca.calls == [("quotes", ["MSFT", "RHM.DE"])]
    assert [c for c in fmp.calls if c[0] == "quote"] == [("quote", "RHM.DE", None)]

    tauric.calls.clear()
    alpaca.calls.clear()
    batch = client.get_batch_quotes(["AAPL", "MSFT", "RHM.DE"])
    assert batch["AAPL"]["dataSource"] == "tauric"
    assert batch["MSFT"]["dataSource"] == "alpaca"
    assert batch["RHM.DE"]["price"] == 9
    assert tauric.calls == [("quotes", ["AAPL", "MSFT"])]
    assert alpaca.calls == [("quotes", ["MSFT", "RHM.DE"])]


@pytest.mark.parametrize("rel_path", QUOTE_CLIENTS)
def test_every_quote_client_asks_tauric_first(rel_path, env, monkeypatch):
    client = _client(rel_path)
    tauric = FakeTauric(quotes={"AAPL": {"price": 101, "dataSource": "tauric"}})
    client._tauric = tauric
    client._alpaca = FakeAlpaca({"MSFT": SPLIT_ROWS})

    def fake_quote(self_, symbols):
        return [{"symbol": s, "price": 9} for s in symbols.split(",")]

    monkeypatch.setattr(type(client), "_fmp_get_quote", fake_quote)
    if hasattr(client, "get_batch_quotes"):
        got = client.get_batch_quotes(["AAPL", "MSFT", "RHM.DE"])
    else:  # canslim has get_quote only
        got = {q["symbol"]: q for q in client.get_quote("AAPL,MSFT,RHM.DE")}
    assert got["AAPL"]["dataSource"] == "tauric"
    assert got["MSFT"]["dataSource"] == "alpaca"
    assert got["RHM.DE"]["price"] == 9
    assert tauric.calls == [("quotes", ["AAPL", "MSFT"])]
    single = client.get_quote("AAPL")
    assert single[0]["dataSource"] == "tauric"


def test_quotes_tauric_quota_opens_circuit(env, monkeypatch):
    client = _client()
    tauric = FakeTauric(quote_error="quota")
    client._tauric = tauric
    client._alpaca = FakeAlpaca({"AAPL": SPLIT_ROWS})
    monkeypatch.setattr(client, "_request_with_fallback", FakeFmp())
    assert client.get_quote("AAPL")[0]["dataSource"] == "alpaca"
    assert "tauric: quota" in client.last_route_notes
    assert client.get_batch_quotes(["AAPL"])["AAPL"]["dataSource"] == "alpaca"
    assert tauric.calls == [("quotes", ["AAPL"])]
    assert "tauric: skipped (circuit open)" in client.last_route_notes


def test_quotes_unknown_error_kind_propagates(env, monkeypatch):
    client = _client()
    client._tauric = FakeTauric(quote_error="weird")
    client._alpaca = FakeAlpaca({})
    with pytest.raises(KindError):
        client.get_quote("AAPL")


def test_quotes_fmp_forced_skips_tauric_and_alpaca(env, monkeypatch):
    monkeypatch.setenv("MARKET_DATA_SOURCE", "fmp")
    client = _client()
    tauric = FakeTauric(quotes={"AAPL": {"price": 1}})
    client._tauric = tauric
    fmp = FakeFmp(quotes={"AAPL": {"symbol": "AAPL", "price": 9}})
    monkeypatch.setattr(client, "_request_with_fallback", fmp)
    assert client.get_quote("AAPL") == [{"symbol": "AAPL", "price": 9}]
    assert tauric.calls == []


# --- notes ----------------------------------------------------------------------------------


def test_route_notes_exposed(env, monkeypatch):
    monkeypatch.delenv("ALPACA_API_KEY", raising=False)
    client = _client()
    assert client.last_route_notes == []
    monkeypatch.setattr(client, "_request_with_fallback", FakeFmp())
    assert client.get_historical_prices("AAPL", days=5) is None
    assert client.last_route_notes == [
        "alpaca: not_configured",
        "fmp: empty",
        "tauric: not_configured",
    ]

    client._tauric = FakeTauric(bars={"AAPL": TAURIC_ROWS}, provisional=["2026-12-03"])
    client.get_historical_prices("AAPL", days=5, purpose="returns")
    assert client.last_route_notes == ["tauric: provisional 2026-12-03"]

    client.get_quote("RHM.DE")
    assert client.last_route_notes == [
        "tauric: skipped (non-US symbol)",
        "alpaca: not_configured",
        "fmp: empty",
    ]

    # A cache hit reports no routing.
    client.get_historical_prices("AAPL", days=5, purpose="returns")
    assert client.last_route_notes == ["cache: hit"]


def test_tauric_built_once_from_env(env, monkeypatch, tmp_path):
    monkeypatch.setenv("TAURIC_API_KEY", "tk")  # pragma: allowlist secret
    client = _client()
    assert client._tauric is not None
    assert type(client._tauric).__name__ == "TauricData"
