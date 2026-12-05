"""Tests for E4 coverage and earnings scoring. No network: every source is a fake."""

import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
sys.path.insert(
    0, str(Path(__file__).resolve().parents[2] / "skills" / "swing-candidate-metrics" / "scripts")
)

from scripts.evals._sources import CallBudget, Sources  # noqa: E402
from scripts.evals.e4_coverage import (  # noqa: E402
    TauricError,
    analyst_sample,
    earnings_agreement,
    find_tbill,
    fmp_earnings_calendar,
    run_e4,
    score_e4,
    targets_presence,
)

CFG = {
    "analyst_sample": 100,
    "seed": 7,
    "today": "2026-12-04",
    "thresholds": {"earnings_correct": 0.98, "targets_present": 0.95},
    "tbill_queries": ["3-month treasury bill", "t-bill rate"],
}


def test_earnings_agreement_counts():
    t = {"A": "2027-02-01", "B": "2027-02-02", "C": "2027-02-03", "D": None, "E": "2027-02-05"}
    f = {"A": "2027-02-01", "B": "2027-02-09", "C": None, "D": "2027-02-04", "E": "2027-02-05"}
    r = earnings_agreement(t, f)
    assert r["n_both"] == 3
    assert r["same"] == 2
    assert r["differ"] == [{"symbol": "B", "tauric": "2027-02-02", "fmp": "2027-02-09"}]
    assert r["tauric_only"] == ["C"]
    assert r["fmp_only"] == ["D"]


def test_targets_presence_threshold():
    ok = {
        f"S{i}": ({"target_mean_price": 1.0} if i < 95 else {"target_mean_price": None})
        for i in range(100)
    }
    assert targets_presence(ok)["pass"] is True
    assert targets_presence(ok)["present"] == 95
    bad = dict(ok)
    bad["S94"] = None
    r = targets_presence(bad)
    assert r["present"] == 94
    assert r["pass"] is False
    assert r["share"] == 0.94


def _tb_obs(end):
    return {"data": [{"period": {"start": "2026-09-01", "end": end}, "value": 4.1}]}


def test_find_tbill_first_query_without_obs_tries_next():
    searched = []

    def search(q):
        searched.append(q)
        key = "series:A.3m.bill" if q == "q1" else "series:B.3m.bill"
        return [{"key": key, "name": "3-Month Treasury Bill"}]

    def obs(key, limit=30):
        return {"data": []} if key.startswith("series:A") else _tb_obs("2026-11-30")

    r = find_tbill(search, obs, ["q1", "q2"], today="2026-12-04")
    assert searched == ["q1", "q2"]
    assert r["key"] == "series:B.3m.bill" and r["pass"] is True and r["observations"] == 1


def test_find_tbill_monthly_series_with_stale_end_fails():
    key = "series:us.treasury.bill_discount_rate.3m.monthly_avg"
    r = find_tbill(
        lambda q: [{"key": key, "name": "3-Month Treasury Bill"}],
        lambda k, limit=30: _tb_obs("2026-09-30"),
        ["q"],
        today="2026-12-04",
    )
    assert r["pass"] is False and r["key"] == key
    assert r["reason"] == "latest value 2026-09-30 is older than 45 days"


def test_find_tbill_ignores_series_that_are_not_3m_tbill():
    hits = [
        {"key": "series:us.cpi", "name": "Consumer Price Index"},
        {"key": "series:us.treasury.bill.6m", "name": "6-Month Treasury Bill"},
        {"key": "series:us.treasury.note.3m", "name": "3-Month Note"},
    ]
    r = find_tbill(lambda q: hits, lambda k, limit=30: _tb_obs("2026-12-01"), ["q"], "2026-12-04")
    assert r["pass"] is False and r["reason"].startswith("no 3-month T-bill series")


def test_find_tbill_none():
    r = find_tbill(lambda q: [], lambda k, limit=30: None, ["q1"])
    assert r["pass"] is False
    assert r["key"] is None
    assert "rates_tbill drops Tauric" in r["reason"]


def test_sample_is_seeded():
    pool = [{"symbol": f"T{i:03d}"} for i in range(400)]
    a = analyst_sample(pool, 100, seed=1)
    assert a == analyst_sample(list(reversed(pool)), 100, seed=1)
    assert len(a) == 100 and len(set(a)) == 100
    assert a != analyst_sample(pool, 100, seed=2)


def _report(tmp_path, name, preds):
    p = tmp_path / name
    p.write_text(json.dumps({"predictions": preds}), encoding="utf-8")
    return str(p)


def test_score_e4_only_past_dates(tmp_path):
    path = _report(
        tmp_path,
        "r.json",
        {
            "A": {"tauric": "2026-12-01", "fmp": "2026-12-01"},
            "B": {"tauric": "2027-03-01", "fmp": "2027-03-01"},
        },
    )
    r = score_e4([path], {"A": ["2026-12-01"]}, today="2026-12-04", min_scored=1)
    assert r["tauric"]["scored"] == 1
    assert r["tauric"]["correct"] == 1
    assert r["fmp"]["scored"] == 1
    assert "pending: B 2027-03-01" in r["not_checked"]


def test_score_e4_one_day_tolerance(tmp_path):
    path = _report(tmp_path, "r.json", {"A": {"tauric": "2027-02-23", "fmp": "2027-02-23"}})
    r = score_e4([path], {"A": ["2027-02-24"]}, today="2027-03-01", min_scored=1)
    assert r["tauric"]["correct"] == 1
    r = score_e4([path], {"A": ["2027-02-26"]}, today="2027-03-01", min_scored=1)
    assert r["tauric"]["correct"] == 0
    assert r["tauric"]["pass"] is False


def test_score_e4_no_actual_is_not_a_pass(tmp_path):
    path = _report(
        tmp_path,
        "r.json",
        {"A": {"tauric": "2026-12-01", "fmp": None}, "B": {"tauric": "2026-12-01", "fmp": None}},
    )
    r = score_e4([path], {"A": ["2026-12-01"]}, today="2026-12-04", min_scored=1)
    assert r["tauric"]["scored"] == 1
    assert r["tauric"]["unresolved"] == 1
    assert r["tauric"]["pass"] is None
    assert r["fmp"]["scored"] == 1  # A reported but FMP had no date: a miss
    assert r["fmp"]["pass"] is False


def test_score_e4_pass_when_all_correct(tmp_path):
    preds = {f"S{i}": {"tauric": "2026-12-01", "fmp": None} for i in range(50)}
    path = _report(tmp_path, "r.json", preds)
    r = score_e4([path], {f"S{i}": ["2026-12-01"] for i in range(50)}, today="2026-12-04")
    assert r["tauric"]["scored"] == 50
    assert r["tauric"]["share"] == 1.0
    assert r["tauric"]["pass"] is True
    assert r["fmp"]["scored"] == 50  # FMP had no dates; every reporter is a miss
    assert r["fmp"]["correct"] == 0 and r["fmp"]["pass"] is False


# ---- run_e4 with fakes -------------------------------------------------------------------


class FakeTauric:
    def __init__(self, dates=None, targets=True, fail_after=None, kind="quota", series=True):
        self.dates = dates or {}
        self.targets = targets
        self.fail_after = fail_after
        self.kind = kind
        self.series = series
        self.calls = 0

    def _tick(self, budget=None):
        self.calls += 1
        if self.fail_after is not None and self.calls > self.fail_after:
            raise TauricError(self.kind, "stop")

    def calendar(self, sym):
        self._tick()
        d = self.dates.get(sym)
        return {"earnings": {"earnings_date": d}}

    def analyst(self, sym):
        self._tick()
        return {"target_mean_price": 10.0 if self.targets else None}

    def series_search(self, q):
        self._tick()
        return (
            [{"key": "series:us.treasury.bill.3m", "name": "3-Month Treasury Bill"}]
            if self.series
            else []
        )

    def series_observations(self, key, limit=30):
        self._tick()
        return {"data": [{"period": {"end": "2026-11-30"}, "value": 1}]}


class FakeFmp:
    def __init__(self, rows):
        self.rows = rows
        self.calls = 0

    def _rate_limited_get(self, url, params, quiet=False):
        self.calls += 1
        assert "earnings-calendar" in url
        return self.rows


def _sources(tauric, fmp, budget=None):
    return Sources(tauric=tauric, fmp=fmp)


def test_fmp_earnings_calendar_actual_only():
    rows = [
        {"symbol": "A", "date": "2026-11-02", "epsActual": 1.2},
        {"symbol": "A", "date": "2027-02-01", "epsActual": None},
        {"symbol": "B", "date": "2026-11-03", "epsActual": None},
    ]
    fmp = FakeFmp(rows)
    assert fmp_earnings_calendar(fmp, "2026-11-01", "2027-02-01") == {
        "A": ["2026-11-02", "2027-02-01"],
        "B": ["2026-11-03"],
    }
    assert fmp_earnings_calendar(fmp, "2026-11-01", "2027-02-01", actual_only=True) == {
        "A": ["2026-11-02"]
    }


def _fmp_rows(symbols, date="2027-02-01"):
    return [{"symbol": s, "date": date, "epsActual": None} for s in symbols]


def test_run_e4_happy_path_pending_earnings_verdict():
    syms = ["A", "B"]
    tauric = FakeTauric(dates={"A": "2027-02-01", "B": "2027-02-02"})
    fmp = FakeFmp(_fmp_rows(syms))
    budget = CallBudget(100)
    res = run_e4(_sources(tauric, fmp), syms, ["A", "B"], CFG, budget)
    assert res["predictions"]["A"] == {"tauric": "2027-02-01", "fmp": "2027-02-01"}
    assert res["predictions"]["B"] == {"tauric": "2027-02-02", "fmp": "2027-02-01"}
    assert res["metrics"]["earnings"]["same"] == 1
    assert res["not_checked"] == []
    by = {v["name"]: v for v in res["verdicts"]}
    assert by["Tauric earnings dates"]["pass"] is None
    assert "e4-score" in by["Tauric earnings dates"]["reason"]
    assert "earnings_next" in by["Tauric earnings dates"]["decides"]
    assert by["Tauric analyst targets"]["pass"] is True
    assert "analyst" in by["Tauric analyst targets"]["decides"]
    assert by["Tauric T-bill series"]["pass"] is True
    assert "rates_tbill" in by["Tauric T-bill series"]["decides"]


def test_run_e4_quota_stop_no_verdict_passes():
    syms = ["A", "B", "C", "D"]
    tauric = FakeTauric(dates={s: "2027-02-01" for s in syms}, fail_after=2, kind="quota")
    fmp = FakeFmp(_fmp_rows(syms))
    res = run_e4(_sources(tauric, fmp), syms, syms, CFG, CallBudget(100))
    assert all(v["pass"] is not True for v in res["verdicts"])
    by = {v["name"]: v for v in res["verdicts"]}
    assert "incomplete coverage" in by["Tauric analyst targets"]["reason"]
    assert by["Tauric T-bill series"]["pass"] is None
    nc = res["not_checked"]
    assert len(nc) == len(set(nc))
    assert "earnings C (tauric quota)" in nc
    assert "earnings D (tauric quota)" in nc
    assert not any(n.startswith("earnings A ") for n in nc)
    assert set(res["predictions"]) == {"A", "B"}


def test_run_e4_budget_stop_no_verdict_passes():
    from scripts.evals._sources import _BudgetProxy

    syms = ["A", "B", "C"]
    budget = CallBudget(0)
    tauric = _BudgetProxy(FakeTauric(dates={s: "2027-02-01" for s in syms}), budget)
    fmp = _BudgetProxy(FakeFmp(_fmp_rows(syms)), budget)
    res = run_e4(Sources(tauric=tauric, fmp=fmp), syms, syms, CFG, budget)
    assert all(v["pass"] is None for v in res["verdicts"])
    assert "earnings A (budget exhausted)" in res["not_checked"]
    assert "analyst C (budget exhausted)" in res["not_checked"]
    assert "T-bill series (budget exhausted)" in res["not_checked"]


def test_run_e4_budget_stop_midway():
    from scripts.evals._sources import _BudgetProxy

    syms = [f"S{i}" for i in range(6)]
    budget = CallBudget(4)  # 1 FMP + 3 calendar calls, then exhausted
    tauric = _BudgetProxy(FakeTauric(dates={s: "2027-02-01" for s in syms}), budget)
    fmp = _BudgetProxy(FakeFmp(_fmp_rows(syms)), budget)
    res = run_e4(Sources(tauric=tauric, fmp=fmp), syms, syms, CFG, budget)
    assert all(v["pass"] is not True for v in res["verdicts"])
    nc = res["not_checked"]
    assert len(nc) == len(set(nc))
    assert not any(n.startswith("earnings S0 ") for n in nc)
    assert "earnings S3 (budget exhausted)" in nc
    assert "earnings S5 (budget exhausted)" in nc


def test_run_e4_no_tbill_drops_tauric():
    tauric = FakeTauric(dates={"A": "2027-02-01"}, series=False)
    res = run_e4(_sources(tauric, FakeFmp(_fmp_rows(["A"]))), ["A"], ["A"], CFG, CallBudget(100))
    by = {v["name"]: v for v in res["verdicts"]}
    assert by["Tauric T-bill series"]["pass"] is False
    assert "rates_tbill drops Tauric" in by["Tauric T-bill series"]["reason"]


def test_run_e4_missing_targets_fail_with_full_coverage():
    tauric = FakeTauric(dates={"A": "2027-02-01"}, targets=False)
    res = run_e4(_sources(tauric, FakeFmp(_fmp_rows(["A"]))), ["A"], ["A"], CFG, CallBudget(100))
    by = {v["name"]: v for v in res["verdicts"]}
    assert by["Tauric analyst targets"]["pass"] is False


def test_run_e4_tauric_not_configured():
    res = run_e4(Sources(tauric=None, fmp=FakeFmp([])), ["A"], ["A"], CFG, CallBudget(100))
    assert "tauric" in res["not_configured"]
    assert all(v["pass"] is None for v in res["verdicts"])


def _count_report(tmp_path, n_past, n_pending=0, tauric_none=()):
    preds = {}
    for i in range(n_past):
        preds[f"P{i}"] = {"tauric": "2026-12-01", "fmp": "2026-12-01"}
    for i in range(n_pending):
        preds[f"F{i}"] = {"tauric": "2027-03-01", "fmp": "2027-03-01"}
    for sym in tauric_none:
        preds[sym] = {"tauric": None, "fmp": "2026-12-01"}
    return _report(tmp_path, "c.json", preds)


def test_score_e4_few_correct_plus_pending_is_not_a_pass(tmp_path):
    path = _count_report(tmp_path, 3, n_pending=97)
    actuals = {f"P{i}": ["2026-12-01"] for i in range(3)}
    r = score_e4([path], actuals, today="2026-12-04")
    assert r["tauric"]["correct"] == 3
    assert r["tauric"]["pass"] is None
    assert "too few scored: 3 of 30 needed" in r["verdicts"][0]["reason"]
    assert sum(1 for n in r["not_checked"] if n.startswith("pending: ")) == 97


def test_score_e4_min_scored_boundary(tmp_path):
    for n, expected in ((29, None), (30, True)):
        path = _count_report(tmp_path, n)
        actuals = {f"P{i}": ["2026-12-01"] for i in range(n)}
        r = score_e4([path], actuals, today="2026-12-04")
        assert r["tauric"]["scored"] == n
        assert r["tauric"]["pass"] is expected


def test_score_e4_missing_prediction_for_reporter_is_incorrect(tmp_path):
    path = _count_report(tmp_path, 2, tauric_none=["M1", "M2"])
    actuals = {"P0": ["2026-12-01"], "P1": ["2026-12-01"], "M1": ["2026-12-02"]}
    r = score_e4([path], actuals, today="2026-12-04", min_scored=1)
    assert r["tauric"]["scored"] == 3  # P0, P1 correct; M1 missed; M2 never reported
    assert r["tauric"]["correct"] == 2
    assert "no prediction: tauric M2" in r["not_checked"]
    assert r["tauric"]["pass"] is False


# ---- "Tauric does not have it" counts as a miss, not as not-checked -----------------------


class RefusingTauric(FakeTauric):
    def __init__(self, refuse: dict, **kw):
        super().__init__(**kw)
        self.refuse = refuse  # symbol -> error kind

    def calendar(self, sym):
        if sym in self.refuse:
            raise TauricError(self.refuse[sym], "no")
        return super().calendar(sym)

    def analyst(self, sym):
        if sym in self.refuse:
            raise TauricError(self.refuse[sym], "no")
        return super().analyst(sym)


@pytest.mark.parametrize("kind", ["unsupported", "invalid", "no_data"])
def test_run_e4_refused_symbol_counts_as_missing_target(kind):
    tauric = RefusingTauric({"B": kind}, dates={"A": "2027-02-01"})
    fmp = FakeFmp(_fmp_rows(["A", "B"]))
    res = run_e4(_sources(tauric, fmp), ["A", "B"], ["A", "B"], CFG, CallBudget(100))
    by = {v["name"]: v for v in res["verdicts"]}
    assert res["metrics"]["analyst"]["n"] == 2
    assert res["metrics"]["analyst"]["present"] == 1
    assert by["Tauric analyst targets"]["pass"] is False  # 1 of 2 is under 95%
    assert "incomplete" not in by["Tauric analyst targets"]["reason"]
    assert "incomplete" not in by["Tauric earnings dates"]["reason"]
    assert res["predictions"]["B"]["tauric"] is None
    assert not any(n.startswith(("analyst B", "earnings B")) for n in res["not_checked"])


def test_run_e4_temporary_outage_stays_not_checked():
    tauric = RefusingTauric({"B": "unavailable"}, dates={"A": "2027-02-01"})
    fmp = FakeFmp(_fmp_rows(["A", "B"]))
    res = run_e4(_sources(tauric, fmp), ["A", "B"], ["A", "B"], CFG, CallBudget(100))
    by = {v["name"]: v for v in res["verdicts"]}
    assert by["Tauric analyst targets"]["pass"] is None
    assert "analyst B (tauric: unavailable)" in res["not_checked"]
