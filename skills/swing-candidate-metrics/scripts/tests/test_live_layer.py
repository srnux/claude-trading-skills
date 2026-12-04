"""The real data layer (generated FMPClient, vendored event odds) driven by fake HTTP answers.

No network: the client's HTTP session and the event-odds ``fetch`` are fakes, and any socket
connection fails the test.
"""

from __future__ import annotations

import json
import os
import socket
from datetime import datetime, timezone

import _event_odds
import _fx
import _indicators
import metrics
import pytest
from fakes import TODAY, FakeYf, make_rows

NOW = datetime(2026, 12, 4, 15, 0, tzinfo=timezone.utc)
RATE = _fx.FxRate(rate=1.1, as_of="2026-12-04T15:00:00Z", source="pinned")


@pytest.fixture(autouse=True)
def _no_network(monkeypatch):
    def refuse(*args, **kwargs):
        raise AssertionError("tests must not open a network connection")

    monkeypatch.setattr(socket, "create_connection", refuse)
    monkeypatch.setattr(socket.socket, "connect", refuse)


class _Response:
    def __init__(self, payload, status=200):
        self.status_code = status
        self._payload = payload
        self.text = json.dumps(payload)

    def json(self):
        return self._payload


class _Session:
    """Answers FMP URLs from made-up rows; records the URLs asked for."""

    def __init__(self, series):
        self.series = series
        self.urls = []
        self.headers = {}

    def get(self, url, params=None, timeout=None):
        params = params or {}
        self.urls.append(url)
        symbol = params.get("symbol", "")
        if "historical-price-eod" in url:
            rows = self.series.get(symbol)
            if not rows:
                return _Response([])
            return _Response([dict(r, symbol=symbol) for r in rows])
        if url.endswith("/earnings"):
            return _Response(
                [
                    {"symbol": symbol, "date": "2026-10-20", "epsActual": 1.0},
                    {"symbol": symbol, "date": "2027-01-21", "epsEstimated": 1.2},
                ]
            )
        if url.endswith("/price-target-consensus"):
            return _Response([{"symbol": symbol, "targetConsensus": 140.0, "targetHigh": 160.0}])
        if url.endswith("/quote"):
            return _Response([{"symbol": s, "price": 101.0} for s in symbol.split(",")])
        return _Response({"error": "unknown"}, status=404)


def _live_data(monkeypatch, series):
    monkeypatch.setenv("FMP_API_KEY", "test_key")  # pragma: allowlist secret
    monkeypatch.setenv("MARKET_DATA_SOURCE", "fmp")
    monkeypatch.setenv("MARKET_DATA_ROUTES", "")
    data = metrics.data_from_env()
    data.client.session = _Session(series)
    data.client.RATE_LIMIT_DELAY = 0
    data.yf = None
    return data


def test_report_through_the_generated_client(monkeypatch):
    series = {"SPY": make_rows(base=500, phase=0.3), "AAA": make_rows(base=120, phase=0.1)}
    data = _live_data(monkeypatch, series)
    report = metrics.build_report(["AAA"], 15, [], data, RATE, TODAY, NOW)
    aaa = report["AAA"]
    assert aaa["data_sources"]["bars_levels"] == "fmp"
    assert aaa["data_sources"]["bars_returns"] == "fmp"
    assert aaa["next_earnings"] == "2027-01-21"
    assert aaa["earnings_in_hold"] is False
    assert aaa["data_sources"]["earnings_next"] == "fmp"
    assert aaa["analyst_target_mean"] == 140.0
    assert aaa["analyst_target_mean_eur"] == pytest.approx(round(140 / 1.1, 2))
    assert aaa["data_sources"]["analyst"] == "fmp"
    assert aaa["beta"] is not None
    assert report["market_events"]["notes"] == ["event odds skipped (--no-events)"]
    assert data.client.get_batch_quotes(["AAA"])["AAA"]["price"] == 101.0


def test_no_fmp_key_keeps_fmp_out_of_the_bar_chains(monkeypatch):
    monkeypatch.delenv("FMP_API_KEY", raising=False)
    monkeypatch.setenv("MARKET_DATA_SOURCE", "")
    monkeypatch.setenv("MARKET_DATA_ROUTES", "")  # restored after the test
    monkeypatch.setenv("ALPACA_API_KEY", "a")  # pragma: allowlist secret
    monkeypatch.setenv("ALPACA_SECRET_KEY", "b")  # pragma: allowlist secret
    data = metrics.data_from_env()
    assert data is not None and data.fmp_enabled is False
    data.yf = None
    import _data_routes

    assert "fmp" not in _data_routes.resolve_chain("bars_levels")
    assert "fmp" not in _data_routes.resolve_chain("bars_returns")
    earnings, source, notes = data.earnings_next("AAA", TODAY)
    assert earnings is None and "fmp: not_configured" in notes


def test_main_restores_market_data_routes(tmp_path, monkeypatch):
    monkeypatch.delenv("FMP_API_KEY", raising=False)
    monkeypatch.delenv("MARKET_DATA_ROUTES", raising=False)
    monkeypatch.delenv("MARKET_DATA_SOURCE", raising=False)
    monkeypatch.setenv("ALPACA_API_KEY", "a")  # pragma: allowlist secret
    monkeypatch.setenv("ALPACA_SECRET_KEY", "b")  # pragma: allowlist secret
    seen = []

    def fake_build(*args, **kwargs):
        seen.append(os.environ.get("MARKET_DATA_ROUTES"))
        raise RuntimeError("stop")

    monkeypatch.setattr(metrics, "build_report", fake_build)
    monkeypatch.setattr(metrics.portfolio_reader, "read_holdings", lambda p: [])
    with pytest.raises(RuntimeError):
        metrics.main(["--tickers", "AAA", "--no-eur", "--output-dir", str(tmp_path)])
    assert seen and "bars_levels=alpaca" in seen[0]  # in force during the run
    assert "MARKET_DATA_ROUTES" not in os.environ  # and gone afterwards, even on an error

    monkeypatch.setenv("MARKET_DATA_ROUTES", "")
    with pytest.raises(RuntimeError):
        metrics.main(["--tickers", "AAA", "--no-eur", "--output-dir", str(tmp_path)])
    assert os.environ["MARKET_DATA_ROUTES"] == ""


def test_no_fmp_key_with_fmp_only_source_is_an_error(monkeypatch):
    monkeypatch.delenv("FMP_API_KEY", raising=False)
    monkeypatch.setenv("MARKET_DATA_SOURCE", "fmp")
    monkeypatch.setenv("ALPACA_API_KEY", "a")  # pragma: allowlist secret
    monkeypatch.setenv("ALPACA_SECRET_KEY", "b")  # pragma: allowlist secret
    assert metrics.data_from_env() is None


POLY = {
    "events": [
        {
            "slug": "fed-decision-in-december",
            "title": "Fed Decision in December?",
            "markets": [
                {
                    "question": "Will the Fed cut by 25 bps?",
                    "outcomes": '["Yes", "No"]',
                    "outcomePrices": '["0.62", "0.38"]',
                    "volumeNum": 2_000_000.0,
                    "endDate": "2026-12-16T19:00:00Z",
                    "closed": False,
                    "active": True,
                },
                {
                    "question": "Will three people dissent?",
                    "outcomes": '["Yes", "No"]',
                    "outcomePrices": '["0.05", "0.95"]',
                    "volumeNum": 900.0,
                    "endDate": "2026-12-16T19:00:00Z",
                    "closed": False,
                    "active": True,
                },
                {
                    "question": "Far away?",
                    "outcomes": '["Yes", "No"]',
                    "outcomePrices": '["0.5", "0.5"]',
                    "volumeNum": 5_000_000.0,
                    "endDate": "2027-06-30T00:00:00Z",
                    "closed": False,
                    "active": True,
                },
            ],
        }
    ]
}

KALSHI = {
    "events": [
        {
            "series_ticker": "KXFEDDECISION",
            "markets": [
                {
                    "title": "Fed holds in December?",
                    "status": "active",
                    "yes_bid_dollars": "0.30",
                    "yes_ask_dollars": "0.34",
                    "volume_fp": 5_000_000,
                    "close_time": "2026-12-16T19:00:00Z",
                },
                {"title": "", "status": "active"},
            ],
        }
    ],
    "cursor": "",
}


def _fake_fetch(url):
    if "gamma-api" in url:
        return json.dumps(POLY)
    if "KXFEDDECISION" in url:
        return json.dumps(KALSHI)
    return json.dumps({"events": [], "cursor": ""})


def test_market_events_in_hold_from_vendored_event_odds(tmp_path, monkeypatch):
    series = {"SPY": make_rows(base=500, phase=0.3), "AAA": make_rows(base=120, phase=0.1)}
    data = _live_data(monkeypatch, series)

    def events(start, end):
        return _event_odds.events_in_window(
            start, end, ["fed_decision"], now=NOW, fetch=_fake_fetch
        )

    report = metrics.build_report(["AAA"], 15, [], data, RATE, TODAY, NOW, events_fn=events)
    questions = [e["question"] for e in report["market_events"]["events"]]
    assert "Will the Fed cut by 25 bps?" in questions
    assert "Fed holds in December?" in questions
    assert "Far away?" not in questions  # resolves after the hold period
    md = metrics.render_markdown(report, RATE)
    assert "| fed_decision | kalshi | Fed holds in December?" in md
    assert "illiquid" in md


def test_unreachable_event_sources_are_unavailable_not_none(monkeypatch):
    series = {"SPY": make_rows(base=500, phase=0.3), "AAA": make_rows(base=120, phase=0.1)}
    data = _live_data(monkeypatch, series)

    def down(url):
        raise _event_odds.SourceUnavailable("down")

    def events(start, end):
        return _event_odds.events_in_window(start, end, ["fed_decision"], now=NOW, fetch=down)

    report = metrics.build_report(["AAA"], 15, [], data, RATE, TODAY, NOW, events_fn=events)
    block = report["market_events"]
    assert block["events"] == []
    assert set(block["unavailable"]) == {"fed_decision:polymarket", "fed_decision:kalshi"}
    assert block["notes"]
    md = metrics.render_markdown(report, RATE)
    assert "Event odds unavailable (fed_decision:polymarket, fed_decision:kalshi)" in md
    assert "No market events found" not in md


def test_eu_bars_via_yfinance_and_its_earnings_date(monkeypatch):
    rows = make_rows(base=15, phase=0.9)
    yf = FakeYf({"MWK.DE": rows}, calendars={"MWK.DE": {"Earnings Date": ["2026-12-10"]}})
    data = metrics.MarketData(client=None, tauric=None, yf=yf, fmp_enabled=False)
    got = data.bars("MWK.DE", 300, "returns")
    assert got["source"] == "yfinance" and len(got["rows"]) == len(rows)
    assert got["price_basis"] == "split_dividend_adjusted"
    earnings, source, _notes = data.earnings_next("MWK.DE", TODAY)
    assert (earnings, source) == ("2026-12-10", "yfinance")


def test_yfinance_failure_is_a_note_not_a_crash():
    class Broken:
        def Ticker(self, symbol):  # noqa: N802
            raise RuntimeError("blocked")

    data = metrics.MarketData(client=None, tauric=None, yf=Broken(), fmp_enabled=False)
    got = data.bars("MWK.DE", 300, "returns")
    assert got["rows"] == [] and any("unavailable" in n for n in got["notes"])
    earnings, _source, notes = data.earnings_next("MWK.DE", TODAY)
    assert earnings is None and "yfinance: unavailable" in notes


def test_vendored_indicators_smoke():
    rows = list(reversed(make_rows(n=120)))
    closes = [r["close"] for r in rows]
    highs = [r["high"] for r in rows]
    lows = [r["low"] for r in rows]
    dates = [r["date"] for r in rows]
    assert _indicators.sma(closes, 20)[-1] is not None
    assert _indicators.ema(closes, 20)[-1] is not None
    assert 0 <= _indicators.rsi(closes, 14)[-1] <= 100
    assert _indicators.macd(closes) is not None
    assert _indicators.roc(closes, 20)[-1] is not None
    assert _indicators.stochastic(highs, lows, closes) is not None
    assert _indicators.bollinger(closes) is not None
    assert _indicators.adx(highs, lows, closes) is not None
    assert _indicators.facts(dates, closes, dates[50]) is not None
    sma10 = _indicators.sma(closes, 10)
    sma30 = _indicators.sma(closes, 30)
    assert isinstance(_indicators.crossings(dates, sma10, sma30, dates[40])["events"], list)
    with pytest.raises(ValueError):
        _indicators.atr([None] * 20, lows[:20], closes[:20])


def test_main_writes_reports_with_events_and_portfolio(tmp_path, monkeypatch):
    series = {"SPY": make_rows(base=500, phase=0.3), "AAA": make_rows(base=120, phase=0.1)}
    data = _live_data(monkeypatch, series)
    portfolio = tmp_path / "portfolio.md"
    portfolio.write_text(
        "## Brokerage\n\n| Instrument | Ticker | Type | Weight |\n|---|---|---|---|\n"
        "| Alpha Made Up | AAA | Stock (US) | 50% |\n",
        encoding="utf-8",
    )
    code = metrics.main(
        [
            "--tickers",
            "aaa",
            "--portfolio",
            str(portfolio),
            "--output-dir",
            str(tmp_path / "out"),
            "--eurusd",
            "1.1",
        ],
        data=data,
        events_fn=lambda s, e: [],
        now=NOW,
    )
    assert code == 0
    report = json.loads(next((tmp_path / "out").glob("*.json")).read_text(encoding="utf-8"))
    assert report["correlation"]["holdings"] == ["AAA"]
    assert report["fx"]["eurusd"] == 1.1


def test_main_rejects_zero_hold_days(tmp_path):
    assert metrics.main(["--tickers", "AAA", "--hold-days", "0", "--no-eur"]) == 1
