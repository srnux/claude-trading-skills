"""Offline tests for swing-candidate-metrics (fakes only, made-up names and numbers)."""

from __future__ import annotations

import json
import re
from datetime import date, datetime, timezone

import _fx
import catalysts
import metrics
import pytest
from fakes import TODAY, FakeClient, FakeTauric, FakeYf, make_rows

RATE = _fx.FxRate(rate=1.08, as_of="2026-12-04T15:00:00Z", source="pinned")
NOW = datetime(2026, 12, 4, 15, 0, tzinfo=timezone.utc)

TICKER_FIELDS = {
    "last_close",
    "last_close_eur",
    "data_sources",
    "route_notes",
    "provisional_dates",
    "rs_vs_spy_3m",
    "rs_vs_spy_6m",
    "breakout_volume_ratio",
    "atr14",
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
    "analyst_target_mean",
    "target_headroom_pct",
    "catalysts",
}


def _series():
    return {
        "SPY": make_rows(base=500, phase=0.3),
        "AAA": make_rows(base=120, phase=0.1),
        "BBB": make_rows(base=40, phase=1.7, drift=0.001),
    }


def _tauric():
    return FakeTauric(
        calendar={"AAA": {"earnings": {"earnings_date": "2026-12-18"}}},
        analyst={"AAA": {"target_mean_price": 150.0, "instrument": {"name": "Alpha Made Up"}}},
    )


def _data(series=None, tauric=None, yf=None, fmp_enabled=False):
    return metrics.MarketData(
        FakeClient(series or _series()), tauric=tauric, yf=yf, fmp_enabled=fmp_enabled
    )


def _no_events(start, end):
    return []


def _report(tickers=("AAA", "BBB"), holdings=(), data=None, events=_no_events, hold=15):
    return metrics.build_report(
        list(tickers),
        hold,
        list(holdings),
        data or _data(tauric=_tauric()),
        RATE,
        TODAY,
        NOW,
        events_fn=events,
    )


def test_columns_present_for_each_ticker():
    report = _report()
    for ticker in ("AAA", "BBB"):
        assert TICKER_FIELDS <= set(report[ticker]), TICKER_FIELDS - set(report[ticker])
    aaa = report["AAA"]
    assert aaa["last_close"] == pytest.approx(make_rows(base=120, phase=0.1)[0]["close"])
    assert aaa["last_close_eur"] == pytest.approx(round(aaa["last_close"] / 1.08, 2))
    assert aaa["analyst_target_mean"] == 150.0
    assert aaa["target_headroom_pct"] == pytest.approx(
        round((150.0 / aaa["last_close"] - 1) * 100, 2)
    )
    assert aaa["vol_1y"] is not None and aaa["var95"] is not None
    assert aaa["beta"] is not None and aaa["beta_se"] is not None
    assert aaa["sigma_hold_pct"] == pytest.approx(round(aaa["vol_1y"] * (15 / 252) ** 0.5, 2))
    assert aaa["data_sources"]["bars_levels"] == "alpaca"
    assert aaa["data_sources"]["bars_returns"] == "fmp"
    assert isinstance(aaa["catalysts"], list)
    assert report["fx"] == {"eurusd": 1.08, "as_of": RATE.as_of, "source": "pinned"}
    assert "correlation" in report and "market_events" in report


def test_eur_after_every_usd_in_md():
    def events(start, end):
        return [
            {
                "source": "kalshi",
                "topic": "fed_rates",
                "question": "Fed cut in December?",
                "outcomes": [{"name": "Yes", "price": 0.62}],
                "end_date": "2026-12-16T19:00:00Z",
                "volume_usd": 1_250_000.0,
                "illiquid": False,
                "url": "https://example.invalid/m1",
            },
            {
                "source": "polymarket",
                "topic": "fed_rates",
                "question": "Two cuts by year end?",
                "outcomes": [{"name": "Yes", "price": 0.1}],
                "end_date": "2026-12-20T00:00:00Z",
                "volume_usd": 800.0,
                "illiquid": True,
                "url": "https://example.invalid/m2",
            },
        ]

    report = _report(events=events)
    md = metrics.render_markdown(report, RATE)
    amounts = re.findall(r"\$\d[\d,]*(?:\.\d+)?(.{0,3})", md)
    assert amounts, "the report shows no USD amounts at all"
    for tail in amounts:
        assert tail.startswith(" (€"), md
    assert "Market events in hold" in md
    assert "Fed cut in December?" in md
    assert "Two cuts by year end?" not in md  # illiquid: counted, not listed
    assert "1 illiquid market" in md
    assert len(report["market_events"]["events"]) == 2  # the JSON keeps every market
    assert report["market_events"]["events"][0]["volume_usd_eur"] == pytest.approx(
        round(1_250_000 / 1.08, 2)
    )


def test_breakout_volume_uses_levels_bars():
    series = _series()
    series[("AAA", "levels")] = make_rows(base=120, phase=0.1, last_volume=3_000_000)
    series[("AAA", "returns")] = make_rows(base=120, phase=0.1, volume=500_000)
    data = _data(series=series)
    report = _report(tickers=("AAA",), data=data)
    assert report["AAA"]["breakout_volume_ratio"] == pytest.approx(3.0)
    purposes = {p for s, _d, p in data.client.calls if s == "AAA"}
    assert purposes == {"levels", "returns"}


def test_atr_uses_levels_bars():
    series = _series()
    levels = make_rows(base=120, phase=0.1)
    series[("AAA", "levels")] = levels
    series[("AAA", "returns")] = make_rows(base=60, phase=0.1)
    report = _report(tickers=("AAA",), data=_data(series=series))
    assert report["AAA"]["last_close"] == pytest.approx(levels[0]["close"])
    assert report["AAA"]["atr_pct"] == pytest.approx(
        round(report["AAA"]["atr14"] / levels[0]["close"] * 100, 2)
    )


def test_earnings_in_hold_flag():
    # 2026-12-18 is 10 sessions after Friday 2026-12-04.
    assert metrics.sessions_until(TODAY, date(2026, 12, 18)) == 10
    assert metrics.earnings_in_hold(TODAY, "2026-12-18", 15) is True
    assert metrics.earnings_in_hold(TODAY, "2027-01-15", 15) is False
    assert metrics.earnings_in_hold(TODAY, None, 15) is False
    report = _report(tickers=("AAA",))
    assert report["AAA"]["next_earnings"] == "2026-12-18"
    assert report["AAA"]["earnings_in_hold"] is True
    assert report["AAA"]["data_sources"]["earnings_next"] == "tauric"


def test_earnings_just_after_the_hold_end_across_christmas_is_flagged():
    # Mon 2026-12-21 + 5 weekdays = Mon 2026-12-28, but Fri 12-25 is closed: the real end is 12-29.
    today = date(2026, 12, 21)
    assert metrics.session_after(today, 5) == date(2026, 12, 28)
    assert metrics.earnings_in_hold(today, "2026-12-29", 5) is False  # the false negative
    assert metrics.earnings_near_hold_end(today, "2026-12-29", 5) is True
    assert metrics.earnings_near_hold_end(today, "2026-12-30", 5) is True
    assert metrics.earnings_near_hold_end(today, "2026-12-31", 5) is False  # 3 sessions after
    assert metrics.earnings_near_hold_end(today, "2026-12-24", 5) is False  # inside the hold
    assert metrics.earnings_near_hold_end(today, None, 5) is False


def test_near_hold_end_earnings_get_a_note_and_a_marker():
    # TODAY is Fri 2026-12-04; a 5-session hold ends 12-11, earnings on Mon 12-14.
    tauric = FakeTauric(
        calendar={"AAA": {"earnings": {"earnings_date": "2026-12-14"}}},
        analyst={"AAA": {"target_mean_price": 150.0}},
    )
    report = _report(tickers=("AAA",), data=_data(tauric=tauric), hold=5)
    aaa = report["AAA"]
    assert aaa["earnings_in_hold"] is False
    assert aaa["earnings_near_hold_end"] is True
    assert any("just after the computed hold end" in n for n in aaa["route_notes"])
    assert "no (near hold end)" in metrics.render_markdown(report, RATE)


PORTFOLIO_MD = """# Portfolio Snapshot

## Brokerage

| Instrument | Ticker | Type | Position | Last Price | Market Value | Avg Buy-in | Unrealised P/L | Unrealised % | Realised Gain | Weight |
|---|---|---|---|---|---|---|---|---|---|---|
| Fictional World ETF | FWX | ETF | 10 | 11.00 | 110.00 | 10.00 | 10.00 | 10.0% | 0.00 | 40.0% |
| Zeta Widgets Inc | ZW9 / ZWID | Stock (US) | 2 | 50.00 | 100.00 | 45.00 | 10.00 | 11.1% | 0.00 | 30.0% |
| Quux Systems | QUUX / QXS | Stock (US) | 1 | 20.00 | 20.00 | 25.00 | -5.00 | -20.0% | 0.00 | 5.5% |
| Musterwerk AG | MWK | Stock (DE) | 3 | 15.00 | 45.00 | 14.00 | 3.00 | 7.1% | 0.00 | 15.0% |
| Nordisk Pretend A/S | NPX | Stock (DK) | 1 | 25.00 | 25.00 | 20.00 | 5.00 | 25.0% | 0.00 | 9.5% |
| Odd Thing | ODD | Bond | 1 | 1.00 | 1.00 | 1.00 | 0.00 | 0.0% | 0.00 | |
| **Total** | | | | | 301.00 | | | | | 100% |
| **Brokerage Total** | | | | | 290.00 | | | | | 96.6% |
| Cash and other | | | | | 11.00 | | | | | 3.4% |

## Crypto

| Instrument | Ticker | Type | Position |
|---|---|---|---|
| Fakecoin | FKC | Crypto | 3 |

## Totals

Nothing here.
"""


def test_portfolio_reader_maps_trade_republic_names(tmp_path):
    import portfolio_reader

    path = tmp_path / "portfolio.md"
    path.write_text(PORTFOLIO_MD, encoding="utf-8")
    holdings = portfolio_reader.read_holdings(path)
    by_name = {h["name"]: h for h in holdings}
    assert by_name["Fictional World ETF"]["ticker"] == "FWX.DE"
    assert by_name["Fictional World ETF"]["weight"] == pytest.approx(40.0)
    assert by_name["Zeta Widgets Inc"]["ticker"] == "ZWID"  # digit side is the German code
    assert by_name["Zeta Widgets Inc"]["venue"] == "US"
    assert by_name["Quux Systems"]["ticker"] == "QUUX"
    assert by_name["Musterwerk AG"]["ticker"] == "MWK.DE"
    assert by_name["Musterwerk AG"]["venue"] == "XETRA"
    assert by_name["Nordisk Pretend A/S"]["ticker"] == "NPX.CO"
    assert by_name["Odd Thing"]["ticker"] is None
    assert by_name["Odd Thing"]["note"]
    assert by_name["Odd Thing"]["weight"] is None
    assert "Fakecoin" not in by_name  # crypto table ignored
    assert not any("Total" in h["name"] for h in holdings)
    assert "Brokerage Total" not in by_name and "Cash and other" not in by_name
    assert sum("has no rule" in (h["note"] or "") for h in holdings) == 1  # only the Bond row
    for h in holdings:
        assert set(h) >= {"name", "ticker", "weight", "venue"}


def test_portfolio_reader_override_table(tmp_path):
    import portfolio_reader

    path = tmp_path / "portfolio.md"
    path.write_text(PORTFOLIO_MD, encoding="utf-8")
    overrides = tmp_path / "map.md"
    overrides.write_text(
        "## Overrides\n\n| Instrument | Symbol | Why |\n|---|---|---|\n"
        "| Quux Systems | QXS | test |\n",
        encoding="utf-8",
    )
    holdings = portfolio_reader.read_holdings(path, mapping_path=overrides)
    assert {h["name"]: h["ticker"] for h in holdings}["Quux Systems"] == "QXS"


def test_portfolio_reader_missing_file(tmp_path):
    import portfolio_reader

    assert portfolio_reader.read_holdings(tmp_path / "nope.md") == []


def test_correlation_includes_holdings():
    series = _series()
    series["HOLD"] = make_rows(base=80, phase=2.2)
    yf = FakeYf({"MWK.DE": make_rows(base=15, phase=0.9)})
    holdings = [
        {"name": "Made Up Hold", "ticker": "HOLD", "weight": 20.0, "venue": "US"},
        {"name": "Musterwerk AG", "ticker": "MWK.DE", "weight": 10.0, "venue": "XETRA"},
        {"name": "Odd Thing", "ticker": None, "weight": None, "venue": None, "note": "x"},
    ]
    report = _report(holdings=holdings, data=_data(series=series, yf=yf))
    corr = report["correlation"]
    assert corr["labels"][:2] == ["AAA", "BBB"]
    assert "HOLD" in corr["labels"] and "MWK.DE" in corr["labels"]
    n = len(corr["labels"])
    assert len(corr["matrix"]) == n and all(len(row) == n for row in corr["matrix"])
    assert corr["matrix"][0][0] == pytest.approx(1.0)
    assert corr["holdings"] == ["HOLD", "MWK.DE"]
    md = metrics.render_markdown(report, RATE)
    assert "MWK.DE" in md


def test_eu_holding_without_yfinance_degrades():
    holdings = [{"name": "Musterwerk AG", "ticker": "MWK.DE", "weight": 10.0, "venue": "XETRA"}]
    report = _report(holdings=holdings, data=_data(yf=None))
    assert "MWK.DE" not in report["correlation"]["labels"]
    assert any("yfinance" in n for n in report["correlation"]["notes"])


def test_missing_tauric_degrades_gracefully(tmp_path, monkeypatch):
    data = _data(tauric=None)
    code = metrics.main(
        [
            "--tickers",
            "AAA",
            "--hold-days",
            "15",
            "--portfolio",
            str(tmp_path / "missing.md"),
            "--output-dir",
            str(tmp_path),
            "--eurusd",
            "1.08",
        ],
        data=data,
        events_fn=_no_events,
        now=NOW,
    )
    assert code == 0
    written = sorted(tmp_path.glob("swing_metrics_*.json"))
    assert len(written) == 1
    assert re.match(r"swing_metrics_\d{4}-\d{2}-\d{2}_\d{6}\.json$", written[0].name)
    assert written[0].with_suffix(".md").exists()
    report = json.loads(written[0].read_text(encoding="utf-8"))
    aaa = report["AAA"]
    assert aaa["analyst_target_mean"] is None
    assert aaa["target_headroom_pct"] is None
    assert aaa["next_earnings"] is None
    assert any(n.startswith("analyst:") and "tauric" in n for n in aaa["route_notes"])
    assert aaa["last_close"] is not None


def test_missing_bars_gives_null_fields_not_crash():
    report = _report(tickers=("AAA", "ZZZ"))
    zzz = report["ZZZ"]
    assert TICKER_FIELDS <= set(zzz)
    assert zzz["last_close"] is None and zzz["vol_1y"] is None
    assert any("bars_levels" in n for n in zzz["route_notes"])
    md = metrics.render_markdown(report, RATE)
    assert "ZZZ" in md


def test_provisional_bar_is_excluded():
    series = _series()
    rows = make_rows(base=120, phase=0.1)
    data = _data(series=series)
    original = data.client.get_historical_prices

    def with_provisional(symbol, days=365, purpose="levels"):
        out = original(symbol, days=days, purpose=purpose)
        if symbol == "AAA" and purpose == "returns":
            out = dict(out)
            out["provisional_dates"] = [rows[0]["date"]]
        return out

    data.client.get_historical_prices = with_provisional
    report = _report(tickers=("AAA",), data=data)
    assert report["AAA"]["provisional_dates"] == [rows[0]["date"]]


def _series_with_today_bar():
    """AAA has an unfinished 2026-12-04 bar: 30 minutes of volume, price still moving."""
    series = _series()
    rows = make_rows(base=120, phase=0.1, end=date(2026, 12, 4))
    rows[0] = dict(rows[0], volume=20_000)
    series["AAA"] = rows
    return series, rows


def _report_at(now, series):
    return metrics.build_report(
        ["AAA"],
        15,
        [],
        _data(series=series, tauric=_tauric()),
        RATE,
        TODAY,
        now,
        events_fn=_no_events,
    )


def test_unfinished_session_is_dropped_while_market_open():
    series, rows = _series_with_today_bar()
    report = _report_at(NOW, series)  # 2026-12-04 10:00 New York time
    aaa = report["AAA"]
    assert "2026-12-04" in aaa["provisional_dates"]
    assert aaa["last_close"] == pytest.approx(rows[1]["close"])  # 12-03, the last full day
    assert aaa["breakout_volume_ratio"] == pytest.approx(1.0)  # not 20k / 1M
    assert any("unfinished" in n and "2026-12-04" in n for n in aaa["route_notes"])


def test_session_is_kept_after_the_close():
    series, rows = _series_with_today_bar()
    after_close = datetime(2026, 12, 4, 21, 30, tzinfo=timezone.utc)  # 16:30 New York time
    aaa = _report_at(after_close, series)["AAA"]
    assert "2026-12-04" not in aaa["provisional_dates"]
    assert aaa["last_close"] == pytest.approx(rows[0]["close"])


def test_unfinished_session_rule():
    ny_open = datetime(2026, 12, 2, 14, 58, tzinfo=timezone.utc)  # Wed 09:58 New York
    assert metrics.unfinished_session(ny_open) == "2026-12-02"
    pre_market = datetime(2026, 12, 2, 12, 0, tzinfo=timezone.utc)  # 07:00 New York
    assert metrics.unfinished_session(pre_market) == "2026-12-02"
    closed = datetime(2026, 12, 2, 21, 0, tzinfo=timezone.utc)  # 16:00 New York
    assert metrics.unfinished_session(closed) is None
    saturday = datetime(2026, 12, 5, 15, 0, tzinfo=timezone.utc)
    assert metrics.unfinished_session(saturday) is None


def test_events_window_is_hold_period():
    seen = {}

    def events(start, end):
        seen["window"] = (start, end)
        raise RuntimeError("source down")

    report = _report(events=events, hold=15)
    assert seen["window"][0] == TODAY
    assert seen["window"][1] > TODAY
    assert report["market_events"]["events"] == []
    assert report["market_events"]["notes"]


def test_find_catalysts_stub_returns_empty_list():
    assert catalysts.find_catalysts("AAA", "Alpha Made Up", [], None) == []


def test_main_without_any_key_exits_1(tmp_path, monkeypatch):
    for var in ("FMP_API_KEY", "ALPACA_API_KEY", "ALPACA_SECRET_KEY", "TAURIC_API_KEY"):
        monkeypatch.delenv(var, raising=False)
    code = metrics.main(["--tickers", "AAA", "--output-dir", str(tmp_path), "--no-eur"])
    assert code == 1


def test_non_us_candidates_are_rejected(tmp_path, capsys):
    code = metrics.main(
        [
            "--tickers",
            "AAA",
            "MWK.DE",
            "NPX.CO",
            "--output-dir",
            str(tmp_path),
            "--eurusd",
            "1.08",
            "--portfolio",
            str(tmp_path / "none.md"),
        ],
        data=_data(tauric=_tauric()),
        events_fn=_no_events,
        now=NOW,
    )
    assert code == 0
    err = capsys.readouterr().err
    assert "MWK.DE" in err and "NPX.CO" in err
    report = json.loads(next(tmp_path.glob("swing_metrics_*.json")).read_text(encoding="utf-8"))
    assert "MWK.DE" not in report and "NPX.CO" not in report and "AAA" in report
    assert any("MWK.DE" in n for n in report["meta"]["notes"])


def test_only_non_us_candidates_exit_1(tmp_path):
    code = metrics.main(
        ["--tickers", "MWK.DE", "--output-dir", str(tmp_path), "--no-eur"],
        data=_data(),
        events_fn=_no_events,
        now=NOW,
    )
    assert code == 1
    assert not list(tmp_path.glob("swing_metrics_*"))


def test_raising_bar_source_degrades_to_null_with_note():
    series = _series()
    data = _data(series=series, tauric=_tauric())
    original = data.client.get_historical_prices

    def flaky(symbol, days=365, purpose="levels"):
        if symbol in ("BBB", "HOLD"):
            raise RuntimeError("socket reset")
        return original(symbol, days=days, purpose=purpose)

    data.client.get_historical_prices = flaky

    class Boom:
        def Ticker(self, symbol):  # noqa: N802
            raise RuntimeError("boom")

    data.yf = Boom()
    holdings = [
        {"name": "Made Up Hold", "ticker": "HOLD", "weight": 20.0, "venue": "US"},
        {"name": "Musterwerk AG", "ticker": "MWK.DE", "weight": 10.0, "venue": "XETRA"},
    ]
    report = _report(holdings=holdings, data=data)
    bbb = report["BBB"]
    assert bbb["last_close"] is None and bbb["vol_1y"] is None
    assert any("RuntimeError" in n for n in bbb["route_notes"])
    assert report["AAA"]["last_close"] is not None
    assert "HOLD" not in report["correlation"]["labels"]
    assert any("HOLD" in n for n in report["correlation"]["notes"])


def test_raising_benchmark_source_degrades():
    data = _data(tauric=_tauric())
    original = data.client.get_historical_prices

    def no_spy(symbol, days=365, purpose="levels"):
        if symbol == "SPY":
            raise RuntimeError("down")
        return original(symbol, days=days, purpose=purpose)

    data.client.get_historical_prices = no_spy
    report = _report(tickers=("AAA",), data=data)
    assert report["AAA"]["beta"] is None and report["AAA"]["rs_vs_spy_3m"] is None
    assert report["AAA"]["vol_1y"] is not None
    assert any("SPY" in n for n in report["meta"]["notes"])


# --- per-ticker hold period ------------------------------------------------------------------


def test_each_ticker_uses_its_own_hold_period():
    """MSI (no plan, 15) was measured on LH's 25 sessions when one --hold-days served all."""
    report = metrics.build_report(
        ["AAA", "BBB"],
        15,
        [],
        _data(tauric=_tauric()),
        RATE,
        TODAY,
        NOW,
        events_fn=_no_events,
        hold_by_ticker={"AAA": 25},
    )
    assert report["AAA"]["hold_days"] == 25 and report["BBB"]["hold_days"] == 15
    assert report["AAA"]["hold_until"] == metrics.session_after(TODAY, 25).isoformat()
    assert report["BBB"]["hold_until"] == metrics.session_after(TODAY, 15).isoformat()
    ratio = report["AAA"]["sigma_hold_pct"] / report["BBB"]["sigma_hold_pct"]
    vol_ratio = report["AAA"]["vol_1y"] / report["BBB"]["vol_1y"]
    assert ratio == pytest.approx(vol_ratio * (25 / 15) ** 0.5, rel=0.01)
    assert report["meta"]["hold_days_by_ticker"] == {"AAA": 25, "BBB": 15}
    # the event window covers the longest hold
    assert report["market_events"]["window"]["to"] == report["AAA"]["hold_until"]
    md = metrics.render_markdown(report, RATE)
    assert "AAA 25 sessions" in md


def test_earnings_in_hold_follows_the_ticker_hold():
    # TODAY is Fri 2026-12-04; earnings Mon 12-14 are 6 sessions away.
    tauric = FakeTauric(calendar={"AAA": {"earnings": {"earnings_date": "2026-12-14"}}})
    report = metrics.build_report(
        ["AAA"], 5, [], _data(tauric=tauric), RATE, TODAY, NOW, _no_events, {"AAA": 10}
    )
    assert report["AAA"]["earnings_in_hold"] is True


def test_parse_ticker_hold_syntax():
    assert metrics.parse_tickers(["lh:25", "MSI", "LH"]) == (["LH", "MSI"], {"LH": 25})
    for bad in (["LH:0"], ["LH:x"], ["LH:"]):
        with pytest.raises(ValueError):
            metrics.parse_tickers(bad)


def test_main_accepts_ticker_hold_and_rejects_a_bad_one(tmp_path):
    common = ["--portfolio", str(tmp_path / "none.md"), "--output-dir", str(tmp_path), "--no-eur"]
    code = metrics.main(
        ["--tickers", "AAA:25", "BBB", "--hold-days", "10", *common],
        data=_data(tauric=_tauric()),
        events_fn=_no_events,
        now=NOW,
    )
    assert code == 0
    import json as _json

    out = _json.loads(next(tmp_path.glob("swing_metrics_*.json")).read_text(encoding="utf-8"))
    assert out["AAA"]["hold_days"] == 25 and out["BBB"]["hold_days"] == 10
    assert metrics.main(["--tickers", "AAA:0", *common], data=_data(), now=NOW) == 1
