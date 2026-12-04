"""Tests for scripts/riskstats/riskstats.py (port of TradingAgents risk, beta, correlation)."""

import importlib.util
import json
import math
import random
import subprocess
import sys
from datetime import date, timedelta
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
SOURCE = REPO_ROOT / "scripts" / "riskstats" / "riskstats.py"
FIXTURES = REPO_ROOT / "scripts" / "tests" / "fixtures" / "tradingagents"


def _load():
    spec = importlib.util.spec_from_file_location("riskstats_under_test", SOURCE)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)
    return mod


rs = _load()


def _bars(name):
    return json.loads((FIXTURES / f"{name}_1y.json").read_text(encoding="utf-8"))


def _days(n, start=date(2026, 1, 5)):
    return [(start + timedelta(days=i)).isoformat() for i in range(n)]


def _prices(returns, start=100.0):
    out = [start]
    for r in returns:
        out.append(out[-1] * (1 + r))
    return out


def test_parity_with_tradingagents_lh():
    exp = json.loads((FIXTURES / "LH_expected.json").read_text(encoding="utf-8"))
    lh, spy = _bars("LH"), _bars("SPY")
    window_keys = {
        "1 week": "1w",
        "1 month": "1m",
        "3 months": "3m",
        "6 months": "6m",
        "year to date": "ytd",
        "1 year": "1y",
    }
    for key, rf in (("risk", 0.0), ("risk_rf45", 4.5)):
        e = exp[key]
        got = rs.risk_of(lh["dates"], lh["closes"], 252, rf)
        assert got["from"] == e["from"] and got["to"] == e["to"]
        assert got["n_returns"] == e["returns"]
        assert got["last_close"] == e["last_close"]
        assert {window_keys[w["window"]]: w["return_pct"] for w in e["windows"]} == got["returns"]
        assert {window_keys[w["window"]]: w["from"] for w in e["windows"]} == got["window_from"]
        for mine, theirs in (
            ("total", "total_return_pct"),
            ("annualized", "annualized_return_pct"),
            ("vol", "volatility_pct"),
            ("vol_20d", "volatility_20d_pct"),
            ("var95", "var_95_1d_pct"),
            ("es95", "shortfall_95_1d_pct"),
            ("sharpe", "sharpe"),
            ("sortino", "sortino"),
            ("calmar", "calmar"),
        ):
            assert got[mine] == e[theirs], (key, mine)
        md = e["max_drawdown"]
        assert got["max_drawdown"] == {
            "depth": md["depth_pct"],
            "peak_date": md["peak"],
            "trough_date": md["trough"],
            "recovered_date": md["recovered"],
        }
        for mine, theirs in (("best_day", "best_day"), ("worst_day", "worst_day")):
            d = e[theirs]
            assert got[mine] == (d and {"date": d["date"], "return": d["return_pct"]})
        assert got["notes"] == e["notes"]

    e = exp["relative"]
    got = rs.relative_of((lh["dates"], lh["closes"]), (spy["dates"], spy["closes"]))
    assert got["n_returns"] == e["returns"]
    assert (got["from"], got["to"]) == (e["from"], e["to"])
    for mine, theirs in (
        ("beta", "beta"),
        ("beta_se", "beta_se"),
        ("corr", "correlation"),
        ("r2", "r_squared"),
        ("alpha", "alpha_pct"),
        ("tracking_error", "tracking_error_pct"),
        ("info_ratio", "information_ratio"),
    ):
        assert got[mine] == e[theirs], mine

    e = exp["correlation"]
    got = rs.correlate({"A": (lh["dates"], lh["closes"]), "SPY": (spy["dates"], spy["closes"])})
    assert got["labels"] == e["labels"]
    assert got["observations"] == e["observations"]
    assert got["matrix"] == e["matrix"]


def test_hand_computed_small_series():
    closes = [100.0, 110.0, 99.0, 108.9, 119.79]
    got = rs.risk_of(_days(5), closes)
    assert got["total"] == 19.79
    assert got["max_drawdown"] == {
        "depth": -10.0,
        "peak_date": "2026-01-06",
        "trough_date": "2026-01-07",
        "recovered_date": "2026-01-09",
    }
    assert got["best_day"]["return"] == 10.0 and got["best_day"]["date"] == "2026-01-06"
    assert got["worst_day"] == {"date": "2026-01-07", "return": -10.0}
    assert got["returns"] == {}  # every window starts before the first close
    assert got["vol"] is None and got["sharpe"] is None and got["annualized"] is None
    assert any("volatility" in n for n in got["notes"])


def test_var_needs_100_returns():
    rng = random.Random(1)
    rets = [rng.gauss(0.0005, 0.01) for _ in range(99)]
    got = rs.risk_of(_days(100), _prices(rets))
    assert got["n_returns"] == 99
    assert got["var95"] is None and got["es95"] is None
    assert any("VaR" in n for n in got["notes"])
    got = rs.risk_of(_days(101), _prices(rets + [-0.03]))
    assert got["var95"] is not None and got["es95"] is not None and got["var95"] > 0


def test_annualized_needs_90_days():
    rng = random.Random(2)
    rets = [rng.gauss(0.001, 0.01) for _ in range(89)]
    assert rs.risk_of(_days(90), _prices(rets))["annualized"] is None  # span 89 days
    got = rs.risk_of(_days(91), _prices(rets + [0.001]))  # span 90 days
    assert got["annualized"] is not None


def test_beta_se_matches_closed_form():
    rng = random.Random(7)
    n = 400
    x = [rng.gauss(0.0004, 0.01) for _ in range(n)]
    y = [2 * xi + rng.gauss(0, 0.004) for xi in x]
    dates = _days(n + 1)
    got = rs.relative_of((dates, _prices(y)), (dates, _prices(x)))
    # closed form with the same simple returns
    ra = [b / a - 1 for a, b in zip(_prices(y)[:-1], _prices(y)[1:])]
    rb = [b / a - 1 for a, b in zip(_prices(x)[:-1], _prices(x)[1:])]
    ma, mb = sum(ra) / n, sum(rb) / n
    sxy = sum((p - ma) * (q - mb) for p, q in zip(ra, rb))
    sxx = sum((q - mb) ** 2 for q in rb)
    beta = sxy / sxx
    resid = sum((p - ma - beta * (q - mb)) ** 2 for p, q in zip(ra, rb))
    se = math.sqrt(resid / (n - 2) / sxx)
    assert got["beta"] == pytest.approx(beta, abs=5e-5)
    assert got["beta_se"] == pytest.approx(se, abs=5e-5)
    assert abs(got["beta"] - 2) < 3 * got["beta_se"]
    assert 0 < got["r2"] <= 1


def test_relative_needs_60_returns():
    rng = random.Random(3)
    x = [rng.gauss(0, 0.01) for _ in range(59)]
    dates = _days(60)
    with pytest.raises(ValueError, match="at least 60"):
        rs.relative_of((dates, _prices(x)), (dates, _prices(x)))


def test_correlate_aligns_on_shared_dates_only():
    rng = random.Random(5)
    dates = _days(30)
    a = _prices([rng.gauss(0, 0.01) for _ in range(29)])
    b = _prices([rng.gauss(0, 0.01) for _ in range(29)])
    # b misses its first five and last three dates; an extra date exists only in b
    b_dates = dates[5:27] + ["2030-01-01"]
    b_vals = b[5:27] + [50.0]
    got = rs.correlate({"A": (dates, a), "B": (b_dates, b_vals)})
    assert got["observations"] == 22
    assert got["labels"] == ["A", "B"]
    assert got["matrix"][0][0] == pytest.approx(1.0) and got["matrix"][0][1] == got["matrix"][1][0]
    ra = [q / p - 1 for p, q in zip(a[5:26], a[6:27])]
    rb = [q / p - 1 for p, q in zip(b[5:26], b[6:27])]
    mx, my = sum(ra) / len(ra), sum(rb) / len(rb)
    cov = sum((p - mx) * (q - my) for p, q in zip(ra, rb))
    vx = sum((p - mx) ** 2 for p in ra)
    vy = sum((q - my) ** 2 for q in rb)
    assert got["matrix"][0][1] == pytest.approx(cov / math.sqrt(vx * vy))


def test_nan_or_none_close_dropped_not_zero():
    dates = _days(6)
    clean = rs.risk_of(
        [dates[0], dates[1], dates[3], dates[4], dates[5]], [100, 101, 103, 104, 106]
    )
    dirty = rs.risk_of(dates, [100, 101, None, 103, 104, 106])
    nan = rs.risk_of(dates, [100, 101, float("nan"), 103, 104, 106])
    assert dirty["n_returns"] == clean["n_returns"] == 4
    assert dirty["total"] == clean["total"] == nan["total"] == 6.0
    assert dirty["worst_day"] is None  # no -100% day from a zero close
    assert nan["worst_day"] is None


def test_mismatched_lengths_and_nonpositive_close_raise():
    with pytest.raises(ValueError):
        rs.risk_of(["2026-01-01", "2026-01-02"], [1.0])
    with pytest.raises(ValueError):
        rs.risk_of(["2026-01-01", "2026-01-02"], [1.0, 0.0])


def test_sync_check_works_with_no_consumers():
    out = subprocess.run(
        [sys.executable, str(REPO_ROOT / "scripts" / "sync_riskstats.py"), "--check"],
        capture_output=True,
        text=True,
    )
    assert out.returncode == 0, out.stdout + out.stderr


def test_vendored_copies_are_current():
    spec = importlib.util.spec_from_file_location(
        "sync_riskstats_under_test", REPO_ROOT / "scripts" / "sync_riskstats.py"
    )
    sync = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = sync
    spec.loader.exec_module(sync)
    stale = []
    for src, name in sync.MODULES:
        expected = sync.expected_text(src)
        for skill in sync.consumers():
            target = REPO_ROOT / "skills" / skill / "scripts" / name
            if not target.exists() or target.read_text(encoding="utf-8") != expected:
                stale.append(str(target))
    assert not stale, f"stale copies, run python3 scripts/sync_riskstats.py: {stale}"


def test_ported_file_header_and_stdlib_only():
    text = SOURCE.read_text(encoding="utf-8")
    assert text.startswith(
        "# Portions Copyright 2026 Tauric Research, Apache-2.0; "
        "ported and modified for claude-trading-skills."
    )
