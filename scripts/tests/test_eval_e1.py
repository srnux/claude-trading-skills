"""Tests for E1 price agreement. No network: every source is a fake."""

import sys
from datetime import date, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
sys.path.insert(
    0, str(Path(__file__).resolve().parents[2] / "skills" / "swing-candidate-metrics" / "scripts")
)

import pytest  # noqa: E402

from scripts.evals import e1_prices  # noqa: E402
from scripts.evals._sources import CallBudget, Sources, sp500_constituents  # noqa: E402
from scripts.evals.e1_prices import (  # noqa: E402
    align,
    bp_diffs,
    close_stats,
    run_e1,
    volume_stats,
)

CFG = {
    "days": 5,
    "min_symbols": 1,
    "thresholds": {
        "median_abs_bp": 2.0,
        "share_over_10bp": 0.005,
        "volume_tolerance": 0.05,
        "volume_share_within": 0.95,
        "missing_share": 0.002,
    },
}
DATES = [(date(2026, 12, 4) - timedelta(days=i)).isoformat() for i in range(25)]  # newest first


def rows(close=100.0, volume=1000, adj=True, dates=DATES):
    out = []
    for d in dates:
        r = {
            "date": d,
            "open": close,
            "high": close,
            "low": close,
            "close": close,
            "volume": volume,
        }
        if adj:
            r["adjClose"] = close
        out.append(r)
    return out


class FakeTauric:
    def __init__(self, budget=None, provisional=(), error=None, close=100.0):
        self.calls = []
        self.budget, self.provisional, self.error, self.close = budget, provisional, error, close

    def daily_bars(self, sym, days):
        if self.budget:
            self.budget.spend(1)
        self.calls.append(sym)
        if self.error:
            raise self.error
        return {"rows": rows(self.close, adj=False), "provisional_dates": list(self.provisional)}


class FakeAlpaca:
    def __init__(self, budget=None):
        self.budget = budget

    def daily_bars(self, symbols, days):
        if self.budget:
            self.budget.spend(1)
        return {s: rows(adj=False) for s in symbols}


class FakeFmp:
    def __init__(self, budget=None, adj=True):
        self.budget, self.adj = budget, adj

    def get_historical_prices(self, sym, days, purpose="returns"):
        if self.budget:
            self.budget.spend(1)
        hist = [dict(r, dataSource="fmp") for r in rows(adj=self.adj)]
        return {"symbol": sym, "historical": hist, "dataSource": "fmp"}


def test_align_by_date_not_index():
    a = [{"date": d, "close": 1.0} for d in ("2026-12-03", "2026-12-04", "2026-12-05")]
    b = [{"date": d, "close": 2.0} for d in ("2026-12-06", "2026-12-05", "2026-12-04")]
    out = align(a, b, "close")
    assert [p[0] for p in out["pairs"]] == ["2026-12-04", "2026-12-05"]
    assert out["missing_a"] == ["2026-12-06"]
    assert out["missing_b"] == ["2026-12-03"]


def test_bp_diffs():
    assert bp_diffs([("d", 100.0, 100.02)])[0] == pytest.approx(2.0, abs=1e-2)
    assert bp_diffs([("d", 100.0, 100.02)])[0] == pytest.approx(1.9996, abs=1e-3)
    assert bp_diffs([("d", 1.0, 0), ("d2", 1.0, None)]) == []
    assert bp_diffs([("d", 100.02, 100.0)])[0] == pytest.approx(2.0, abs=1e-6)


def test_close_stats_thresholds():
    t = CFG["thresholds"]
    ok = close_stats([1.0] * 999 + [20.0], t)
    assert ok["median_abs_bp"] == 1
    assert ok["share_over_10bp"] == 0.001
    assert ok["pass_median"] and ok["pass_tail"]
    bad = close_stats([1.0] * 990 + [20.0] * 10, t)
    assert bad["pass_tail"] is False


def test_volume_stats():
    pairs = [("d", 100, 103)] * 95 + [("d", 100, 200)] * 5
    out = volume_stats(pairs, CFG["thresholds"])
    assert out["share_within"] == 0.95
    assert out["pass"] is True


def test_provisional_sessions_excluded():
    b = CallBudget(50)
    src = Sources(tauric=FakeTauric(b, provisional=DATES[:2]), alpaca=FakeAlpaca(b), fmp=FakeFmp(b))
    res = run_e1(src, ["AAA"], CFG, b)
    assert res["provisional_excluded"] == 2
    assert res["per_symbol"]["AAA"]["tauric_vs_ref_adj"]["n"] == 23


def test_missing_source_not_failed():
    b = CallBudget(50)
    src = Sources(tauric=None, alpaca=FakeAlpaca(b), fmp=FakeFmp(b))
    res = run_e1(src, ["AAA"], CFG, b)
    verdicts = {v["name"]: v for v in res["verdicts"]}
    assert verdicts["Tauric bars"]["pass"] is None
    assert verdicts["Tauric bars"]["reason"] == "not configured"
    assert verdicts["Alpaca bars"]["pass"] is True
    assert "tauric" in res["not_configured"]


def test_budget_exhausted_lists_unchecked():
    b = CallBudget(3)
    src = Sources(tauric=FakeTauric(b), alpaca=FakeAlpaca(b), fmp=FakeFmp(b))
    syms = ["A", "B", "C", "D", "E"]
    res = run_e1(src, syms, CFG, b)
    listed = [item.split(" ")[0] for item in res["not_checked"]]
    assert sorted(listed) == ["B", "C", "D", "E"]  # exactly the unprocessed, no duplicates
    assert all(v["pass"] is not True for v in res["verdicts"])
    assert all("incomplete coverage: 1 of 5" in v["reason"] for v in res["verdicts"])


def test_quota_stops_tauric_only():
    b = CallBudget(50)
    err = e1_prices.TauricError("quota", "out of quota")
    tauric = FakeTauric(b, error=err)
    src = Sources(tauric=tauric, alpaca=FakeAlpaca(b), fmp=FakeFmp(b))
    res = run_e1(src, ["A", "B", "C"], CFG, b)
    assert tauric.calls == ["A"]
    assert "tauric: quota" in res["notes"]
    verdicts = {v["name"]: v for v in res["verdicts"]}
    assert verdicts["Alpaca bars"]["pass"] is True
    assert verdicts["Tauric bars"]["pass"] is None
    assert all(v["pass"] is not True for v in res["verdicts"] if v["name"] == "Tauric bars")
    assert res["per_symbol"]["C"]["alpaca_vs_ref"]["n"] == 25


def test_no_adjclose_not_comparable():
    b = CallBudget(50)
    src = Sources(tauric=FakeTauric(b), alpaca=FakeAlpaca(b), fmp=FakeFmp(b, adj=False))
    res = run_e1(src, ["AAA"], CFG, b)
    assert res["metrics"]["tauric_vs_ref_adj"] == "not comparable (no fmp adjClose)"
    assert res["metrics"]["alpaca_vs_ref"]["close"]["n"] == 25


def test_every_metric_explained():
    b = CallBudget(50)
    src = Sources(tauric=FakeTauric(b), alpaca=FakeAlpaca(b), fmp=FakeFmp(b))
    res = run_e1(src, ["AAA"], CFG, b)
    from scripts.evals._report import _flatten

    for name in _flatten(res["metrics"]):
        assert name in e1_prices.EXPLANATIONS, name


def test_sp500_constituents_and_health_care():
    csv_text = (
        "Symbol,Security,GICS Sector,GICS Sub-Industry\n"
        "LH,Labcorp,Health Care,Health Care Services\n"
        "BRK.B,Berkshire,Financials,Insurance\n"
        "JNJ,J&J,Health Care,Pharmaceuticals\n"
    )
    seen = {}

    def fake_get(url, headers, timeout):
        seen["url"] = url
        return csv_text

    rows_ = sp500_constituents(fake_get)
    assert rows_[1] == {"symbol": "BRK-B", "name": "Berkshire", "sector": "Financials"}
    assert seen["url"].endswith("/s-and-p-500-companies/main/data/constituents.csv")
    assert e1_prices.universe_health_care(fake_get) == ["LH", "JNJ", "SPY"]


class PartialAlpaca(FakeAlpaca):
    def daily_bars(self, symbols, days):
        out = super().daily_bars(symbols, days)
        return {s: r for s, r in out.items() if s in ("A", "B")}


def test_symbols_without_alpaca_bars_downgrade_verdict():
    b = CallBudget(50)
    src = Sources(tauric=FakeTauric(b), alpaca=PartialAlpaca(b), fmp=FakeFmp(b))
    res = run_e1(src, ["A", "B", "C", "D", "E"], CFG, b)
    verdicts = {v["name"]: v for v in res["verdicts"]}
    assert verdicts["Alpaca bars"]["pass"] is None
    assert "incomplete coverage: 2 of 5" in verdicts["Alpaca bars"]["reason"]
    assert "alpaca: no bars for C" in res["notes"]
    assert "C (alpaca: no bars)" in res["not_checked"]
    assert verdicts["Tauric bars"]["pass"] is True


def test_tauric_non_stop_error_downgrades_verdict():
    b = CallBudget(50)
    err = e1_prices.TauricError("not_found", "no such symbol")
    src = Sources(tauric=FakeTauric(b, error=err), alpaca=FakeAlpaca(b), fmp=FakeFmp(b))
    res = run_e1(src, ["A", "B"], CFG, b)
    verdicts = {v["name"]: v for v in res["verdicts"]}
    assert verdicts["Tauric bars"]["pass"] is None


def test_too_few_sessions_is_not_a_pass():
    b = CallBudget(50)
    src = Sources(tauric=FakeTauric(b), alpaca=FakeAlpaca(b), fmp=FakeFmp(b))
    short = DATES[:10]
    src.alpaca.daily_bars = lambda syms, days: {s: rows(adj=False, dates=short) for s in syms}
    src.fmp.get_historical_prices = lambda sym, days, purpose="returns": {
        "historical": [dict(r, dataSource="fmp") for r in rows(dates=short)],
        "dataSource": "fmp",
    }
    res = run_e1(src, ["A"], CFG, b)
    verdicts = {v["name"]: v for v in res["verdicts"]}
    assert verdicts["Alpaca bars"]["pass"] is None
    assert "too little data" in verdicts["Alpaca bars"]["reason"]


LONG = [(date(2026, 12, 4) - timedelta(days=i)).isoformat() for i in range(252)]


class LongFmp(FakeFmp):
    def get_historical_prices(self, sym, days, purpose="returns"):
        hist = [dict(r, dataSource="fmp") for r in rows(dates=LONG)]
        return {"symbol": sym, "historical": hist, "dataSource": "fmp"}


def _long_cfg(**extra):
    return {**CFG, "days": 252, **extra}


def test_short_tauric_history_is_not_a_pass_and_shows_the_gap():
    b = CallBudget(50)
    src = Sources(tauric=FakeTauric(b), alpaca=FakeAlpaca(b), fmp=LongFmp(b))
    src.tauric.daily_bars = lambda sym, days: {
        "rows": rows(adj=False, dates=LONG[:30]),
        "provisional_dates": [],
    }
    src.alpaca.daily_bars = lambda syms, days: {s: rows(adj=False, dates=LONG) for s in syms}
    res = run_e1(src, ["A"], _long_cfg(), b)
    verdicts = {v["name"]: v for v in res["verdicts"]}
    assert verdicts["Tauric bars"]["pass"] is not True
    assert verdicts["Alpaca bars"]["pass"] is True
    detail = res["per_symbol"]["A"]["tauric_vs_ref_adj"]
    assert detail["n"] == 30 and detail["missing"] == 252 - 30 - e1_prices.EDGE_SLACK
    assert res["metrics"]["missing_share"]["tauric"] > 0.8
    assert "A (tauric: short history)" in res["not_checked"]


def test_edge_slack_excuses_a_few_sessions_only():
    b = CallBudget(50)
    src = Sources(tauric=FakeTauric(b), alpaca=FakeAlpaca(b), fmp=LongFmp(b))
    src.alpaca.daily_bars = lambda syms, days: {s: rows(adj=False, dates=LONG[2:-3]) for s in syms}
    src.tauric.daily_bars = lambda sym, days: {
        "rows": rows(adj=False, dates=LONG[8:]),
        "provisional_dates": [],
    }
    res = run_e1(src, ["A"], _long_cfg(), b)
    assert res["per_symbol"]["A"]["alpaca_vs_ref"]["missing"] == 0
    assert res["per_symbol"]["A"]["tauric_vs_ref_adj"]["missing"] == 3  # 8 recent, 5 excused


def test_smoke_run_below_min_symbols_is_not_checked():
    b = CallBudget(50)
    src = Sources(tauric=FakeTauric(b), alpaca=FakeAlpaca(b), fmp=FakeFmp(b))
    cfg = {k: v for k, v in CFG.items() if k != "min_symbols"}
    res = run_e1(src, ["A", "B"], cfg, b)
    for v in res["verdicts"]:
        assert v["pass"] is None and v["reason"] == "smoke run: fewer than 10 symbols"


def test_fmp_reference_from_another_source_is_not_checked():
    b = CallBudget(50)
    src = Sources(tauric=FakeTauric(b), alpaca=FakeAlpaca(b), fmp=FakeFmp(b))
    src.fmp.get_historical_prices = lambda sym, days, purpose="returns": {
        "historical": [dict(r, dataSource="tauric") for r in rows()],
        "dataSource": "tauric",
    }
    res = run_e1(src, ["A"], CFG, b)
    assert "A (fmp reference not from fmp)" in res["not_checked"]
    assert all(v["pass"] is None for v in res["verdicts"])
    assert res["per_symbol"]["A"] == {}


def test_fmp_reference_with_foreign_route_source_is_not_checked():
    b = CallBudget(50)
    fmp = FakeFmp(b)
    fmp.last_route_source = "alpaca"
    src = Sources(tauric=FakeTauric(b), alpaca=FakeAlpaca(b), fmp=fmp)
    res = run_e1(src, ["A"], CFG, b)
    assert "A (fmp reference not from fmp)" in res["not_checked"]


def test_config_sets_e1_min_symbols_to_10():
    from scripts.evals._sources import load_config

    assert load_config()["e1"]["min_symbols"] == 10


def _run_with_tauric_dates(dates):
    b = CallBudget(50)
    src = Sources(tauric=FakeTauric(b), alpaca=FakeAlpaca(b), fmp=LongFmp(b))
    src.tauric.daily_bars = lambda sym, days: {
        "rows": rows(adj=False, dates=dates),
        "provisional_dates": [],
    }
    src.alpaca.daily_bars = lambda syms, days: {s: rows(adj=False, dates=LONG) for s in syms}
    res = run_e1(src, ["A"], _long_cfg(), b)
    return res, {v["name"]: v for v in res["verdicts"]}


def test_one_missing_day_stays_compared_and_is_counted():
    dates = [d for i, d in enumerate(LONG) if i != 100]
    res, verdicts = _run_with_tauric_dates(dates)
    assert res["per_symbol"]["A"]["tauric_vs_ref_adj"]["missing"] == 1
    assert not any("short history" in n for n in res["not_checked"])
    assert verdicts["Tauric bars"]["pass"] is False  # 1/252 is over missing_share 0.002


def test_twelve_missing_days_compared_but_fails_on_missing_share():
    dates = [d for i, d in enumerate(LONG) if not 50 <= i < 62]
    res, verdicts = _run_with_tauric_dates(dates)
    assert res["per_symbol"]["A"]["tauric_vs_ref_adj"]["missing"] == 12
    assert not any("short history" in n for n in res["not_checked"])
    assert verdicts["Tauric bars"]["pass"] is False


# --- yfinance as the reference (the user's FMP plan serves no history) ---

YF_CFG = {**CFG, "reference": "yfinance"}


class FakeYf:
    def __init__(self, budget=None, adj=True):
        self.budget, self.adj, self.calls = budget, adj, []

    def get_historical_prices(self, sym, days, purpose="returns"):
        if self.budget:
            self.budget.spend(1)
        self.calls.append(sym)
        hist = [dict(r, dataSource="yfinance") for r in rows(adj=self.adj)]
        return {"symbol": sym, "historical": hist, "dataSource": "yfinance"}


class ExplodingFmp:
    def get_historical_prices(self, *a, **k):
        raise AssertionError("FMP must not be called when the reference is yfinance")


def test_yfinance_reference_is_used_when_configured():
    b = CallBudget(100)
    yf = FakeYf(b)
    src = Sources(tauric=FakeTauric(b), alpaca=FakeAlpaca(b), fmp=ExplodingFmp(), yfinance=yf)
    res = run_e1(src, ["A"], YF_CFG, b)
    assert yf.calls == ["A"]
    assert res["metrics"]["reference"] == "yfinance"
    assert res["per_symbol"]["A"]["tauric_vs_ref_adj"]["n"] == 25
    assert res["per_symbol"]["A"]["alpaca_vs_ref"]["n"] == 25
    assert [v["pass"] for v in res["verdicts"]] == [True, True]
    assert "yfinance" in res["sources_used"]


def test_yfinance_reference_missing_is_not_checked():
    b = CallBudget(100)
    src = Sources(tauric=FakeTauric(b), alpaca=FakeAlpaca(b), fmp=FakeFmp(b), yfinance=None)
    res = run_e1(src, ["A"], YF_CFG, b)
    assert [v["pass"] for v in res["verdicts"]] == [None, None]
    assert res["verdicts"][0]["reason"] == "no yfinance reference (not configured)"


def test_yfinance_reference_from_another_source_is_not_checked():
    b = CallBudget(100)
    yf = FakeYf(b)
    yf.get_historical_prices = lambda sym, days, purpose="returns": {
        "historical": [dict(r, dataSource="fmp") for r in rows()],
        "dataSource": "fmp",
    }
    src = Sources(tauric=FakeTauric(b), alpaca=FakeAlpaca(b), yfinance=yf)
    res = run_e1(src, ["A"], YF_CFG, b)
    assert "A (yfinance reference not from yfinance)" in res["not_checked"]


def test_config_uses_yfinance_reference():
    from scripts.evals._sources import load_config

    assert load_config()["e1"]["reference"] == "yfinance"


def test_yfinance_client_maps_columns_and_symbols():
    import pandas as pd

    from scripts.evals._sources import YFinanceReference

    seen = {}

    def fake_history(symbol, start):
        seen["symbol"] = symbol
        idx = pd.to_datetime(["2026-12-01", "2026-12-02", "2026-12-03", "2026-12-04"])
        return pd.DataFrame(
            {
                "Close": [10.0, 11.0, 12.0, None],
                "Adj Close": [9.5, 10.5, 11.5, 12.5],
                "Volume": [100, 200, 300, 400],
            },
            index=idx,
        )

    out = YFinanceReference(history=fake_history).get_historical_prices("BRK.B", 2)
    assert seen["symbol"] == "BRK-B"
    assert out["dataSource"] == "yfinance"
    # the row without a close is dropped, then only the newest `days` rows are kept
    assert out["historical"] == [
        {
            "date": "2026-12-02",
            "close": 11.0,
            "adjClose": 10.5,
            "volume": 200,
            "dataSource": "yfinance",
        },
        {
            "date": "2026-12-03",
            "close": 12.0,
            "adjClose": 11.5,
            "volume": 300,
            "dataSource": "yfinance",
        },
    ]


def test_reference_with_too_few_days_is_not_checked_for_both():
    b = CallBudget(100)
    yf = FakeYf(b)
    yf.get_historical_prices = lambda sym, days, purpose="returns": {
        "historical": [dict(r, dataSource="yfinance") for r in rows(dates=DATES[:1])],
        "dataSource": "yfinance",
    }
    src = Sources(tauric=FakeTauric(b), alpaca=FakeAlpaca(b), yfinance=yf)
    res = run_e1(src, ["A"], {**YF_CFG, "days": 20}, b)
    assert "A (yfinance: reference has only 1 of 20 days)" in res["not_checked"]
    assert res["per_symbol"]["A"] == {}
    assert [v["pass"] for v in res["verdicts"]] == [None, None]


def test_health_care_universe_drops_excluded_symbols():
    csv_text = (
        "Symbol,Security,GICS Sector,GICS Sub-Industry\n"
        "LH,Labcorp,Health Care,Health Care Services\n"
        "TECH,Bio-Techne,Health Care,Life Sciences Tools\n"
    )
    out = e1_prices.universe_health_care(lambda *a: csv_text, exclude=["TECH"])
    assert out == ["LH", "SPY"]


def test_config_excludes_tech_from_e1():
    from scripts.evals._sources import load_config

    assert load_config()["e1"]["exclude"] == ["TECH"]
