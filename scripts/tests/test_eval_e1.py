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
        return {"symbol": sym, "historical": rows(adj=self.adj)}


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
    assert res["per_symbol"]["AAA"]["tauric_vs_fmp_adj"]["n"] == 23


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
    assert res["per_symbol"]["C"]["alpaca_vs_fmp"]["n"] == 25


def test_no_adjclose_not_comparable():
    b = CallBudget(50)
    src = Sources(tauric=FakeTauric(b), alpaca=FakeAlpaca(b), fmp=FakeFmp(b, adj=False))
    res = run_e1(src, ["AAA"], CFG, b)
    assert res["metrics"]["tauric_vs_fmp_adj"] == "not comparable (no FMP adjClose)"
    assert res["metrics"]["alpaca_vs_fmp"]["close"]["n"] == 25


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
        "historical": rows(dates=short)
    }
    res = run_e1(src, ["A"], CFG, b)
    verdicts = {v["name"]: v for v in res["verdicts"]}
    assert verdicts["Alpaca bars"]["pass"] is None
    assert "too little data" in verdicts["Alpaca bars"]["reason"]
