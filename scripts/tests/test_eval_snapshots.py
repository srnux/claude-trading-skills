"""Tests for snapshot mode and E2 scoring. No network: every source is a fake."""

import json
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
sys.path.insert(
    0, str(Path(__file__).resolve().parents[2] / "skills" / "swing-candidate-metrics" / "scripts")
)

from scripts.evals._sources import BudgetExhausted, CallBudget, Sources  # noqa: E402
from scripts.evals.snapshots import (  # noqa: E402
    append_jsonl,
    odds_snapshot,
    quote_snapshot,
    run_snapshot,
    score_e2,
    session_state,
)

UTC = timezone.utc
NOW = datetime(2026, 12, 4, 15, 0, tzinfo=UTC)  # 10:00 New York, a Friday


def test_session_state_regular_and_closed():
    assert session_state(datetime(2026, 12, 4, 15, 0, tzinfo=UTC)) == "regular"
    assert session_state(datetime(2026, 12, 4, 22, 0, tzinfo=UTC)) == "closed"
    assert session_state(datetime(2026, 12, 5, 15, 0, tzinfo=UTC)) == "closed"


class FakeTauric:
    def __init__(self, items=None, fail=False):
        self.items = items
        self.fail = fail
        self.calls = []

    def _call(self, method, path, query=None, body=None):
        self.calls.append((method, path, body))
        if self.fail:
            raise RuntimeError("boom")
        return {"data": self.items}


class FakeAlpaca:
    def quotes(self, symbols):
        return {s: {"price": 100.5} for s in symbols if s != "ZZZ"}


def _sources(trade_time="2026-12-04T14:59:50Z", tauric=None):
    items = [
        {
            "instrument": {"key": "security:LH"},
            "price": 100.1,
            "price_time": "2026-12-04T14:59:00Z",
            "stale": False,
            "price_age_seconds": 60,
            "market_cap": 5,
        },
        {
            "instrument": {"key": "security:SPY"},
            "price": 200.0,
            "price_time": "2026-12-04T14:00:00Z",
            "stale": True,
            "price_age_seconds": 3600,
        },
    ]
    return Sources(
        tauric=tauric or FakeTauric(items),
        alpaca=FakeAlpaca(),
        latest_trades=lambda syms: {s: {"price": 100.0, "time": trade_time} for s in syms},
    )


def test_quote_snapshot_fields():
    src = _sources()
    lines = quote_snapshot(src, ["LH", "SPY", "ZZZ"], NOW, CallBudget(10))
    assert [ln["symbol"] for ln in lines] == ["LH", "SPY", "ZZZ"]
    lh = lines[0]
    assert lh == {
        "v": 1,
        "ts": "2026-12-04T15:00:00Z",
        "session": "regular",
        "symbol": "LH",
        "trade_price": 100.0,
        "trade_time": "2026-12-04T14:59:50Z",
        "tauric_price": 100.1,
        "tauric_time": "2026-12-04T14:59:00Z",
        "tauric_stale": False,
        "tauric_age_s": 60,
        "tauric_has_mcap": True,
        "alpaca_route_price": 100.5,
    }
    assert lines[1]["tauric_has_mcap"] is False and lines[1]["tauric_stale"] is True
    assert lines[2]["tauric_price"] is None and lines[2]["alpaca_route_price"] is None
    method, path, body = src.tauric.calls[0]
    assert (method, path) == ("POST", "/v1/quotes")
    assert body == {"instruments": ["security:LH", "security:SPY", "security:ZZZ"]}


def test_quote_snapshot_batches_at_50():
    src = _sources(tauric=FakeTauric([]))
    quote_snapshot(src, [f"S{i}" for i in range(120)], NOW, CallBudget(10))
    assert [len(c[2]["instruments"]) for c in src.tauric.calls] == [50, 50, 20]


def test_quote_snapshot_holiday_closed():
    src = _sources(trade_time=(NOW - timedelta(hours=20)).strftime("%Y-%m-%dT%H:%M:%SZ"))
    lines = quote_snapshot(src, ["LH"], NOW, CallBudget(10))
    assert lines[0]["session"] == "closed"


def test_quote_snapshot_tauric_failure_keeps_other_fields():
    src = _sources(tauric=FakeTauric(fail=True))
    line = quote_snapshot(src, ["LH"], NOW, CallBudget(10))[0]
    assert line["tauric_price"] is None and line["trade_price"] == 100.0


class FakeOdds:
    def load_topics(self):
        return {"topics": {"fed": {}, "oil": {}}}

    def fetch_topic(self, topic, now, cfg=None):
        if topic == "oil":
            return {"odds": [], "notes": ["kalshi: unavailable for X (HTTP 500)"], "dropped": 0,
                    "unavailable": ["kalshi"]}  # fmt: skip
        return {
            "odds": [
                {
                    "source": "polymarket",
                    "question": "Cut in Dec?",
                    "outcomes": [{"name": "No", "price": 0.3}, {"name": "Yes", "price": 0.7}],
                    "rules": "Resolves Yes if the Fed cuts.",
                    "fetched_at": "2026-12-04T14:59:59Z",
                    "volume_usd": 50000.0,
                    "end_date": "2026-12-10T00:00:00Z",
                    "illiquid": False,
                    "url": "https://example.test/m",
                }
            ],
            "notes": [],
            "dropped": 0,
            "unavailable": [],
        }


def test_odds_market_key_falls_back_to_question():
    class NoUrl(FakeOdds):
        def fetch_topic(self, topic, now, cfg=None):
            got = super().fetch_topic(topic, now, cfg)
            for item in got["odds"]:
                item["url"] = None
            return got

    lines = odds_snapshot(NoUrl(), NOW, CallBudget(10))
    assert lines[0]["market_key"] == "polymarket||Cut in Dec?"


def test_odds_market_key_separates_markets_sharing_a_url():
    class TwoStrikes(FakeOdds):
        def fetch_topic(self, topic, now, cfg=None):
            got = super().fetch_topic(topic, now, cfg)
            if got["odds"]:
                got["odds"].append(dict(got["odds"][0], question="Cut by 50bp?"))
            return got

    lines = [ln for ln in odds_snapshot(TwoStrikes(), NOW, CallBudget(10)) if "outcome" in ln]
    keys = {ln["market_key"] for ln in lines}
    assert len(keys) == 2
    assert all(ln["v"] == 1 for ln in lines)


def test_odds_snapshot_unavailable_line():
    budget = CallBudget(10)
    lines = odds_snapshot(FakeOdds(), NOW, budget)
    assert len(lines) == 3  # two outcome lines for the fed market, one unavailable marker
    no, yes = lines[0], lines[1]
    assert (no["outcome"], no["price"]) == ("No", 0.3)
    assert (yes["outcome"], yes["price"]) == ("Yes", 0.7)
    assert no["market_key"] == yes["market_key"] == "polymarket|https://example.test/m|Cut in Dec?"
    assert "outcomes" not in no
    for market in (no, yes):
        assert market["topic"] == "fed" and market["rules"] == "Resolves Yes if the Fed cuts."
        assert market["fetched_at"] == "2026-12-04T14:59:59Z"
        assert market["volume_usd"] == 50000.0 and market["close_time"] == "2026-12-10T00:00:00Z"
        assert market["illiquid"] is False and market["url"] == "https://example.test/m"
    marker = lines[2]
    assert marker["unavailable"] is True and marker["source"] == "kalshi"
    assert marker["topic"] == "oil" and "HTTP 500" in marker["note"]
    assert budget.used == 2


def test_append_jsonl_appends(tmp_path):
    p1 = append_jsonl([{"a": 1}], str(tmp_path), "quotes", NOW)
    p2 = append_jsonl([{"a": 2}], str(tmp_path), "quotes", NOW)
    assert p1 == p2 and p1.endswith("quotes" + p1[-17:])
    assert Path(p1).name == "2026-12-04.jsonl"
    rows = [json.loads(x) for x in Path(p1).read_text(encoding="utf-8").splitlines()]
    assert rows == [{"a": 1}, {"a": 2}]


def test_run_snapshot_counts_and_budget_stop(tmp_path):
    src = _sources()
    src.event_odds = FakeOdds()
    out = run_snapshot(src, "all", {"symbols": ["LH", "SPY"]}, str(tmp_path), NOW, CallBudget(50))
    assert out["counts"] == {"quotes": 2, "odds": 3}
    tiny_budget = CallBudget(0)
    src.latest_trades = lambda syms: tiny_budget.spend(1)  # a budget-counted call, as in real runs
    tiny = run_snapshot(src, "quotes", {"symbols": ["LH"]}, str(tmp_path), NOW, tiny_budget)
    assert tiny["counts"] == {} and tiny["notes"]


def test_run_snapshot_rejects_unknown_kind(tmp_path):
    with pytest.raises(ValueError):
        run_snapshot(Sources(), "bogus", {"symbols": []}, str(tmp_path), NOW, CallBudget(1))


# ---- scoring -------------------------------------------------------------------------------

SYMS = ["AAA", "BBB"]


def _line(day, sym, *, t_price=100.01, a_price=100.03, stale_right=True, session="regular", n=0):
    trade_time = datetime(2026, 12, day, 15, 0, 0, tzinfo=UTC)
    # fresh quote: 30 s behind the trade -> correct flag is False
    flag = False if stale_right else True
    return {
        "ts": (trade_time + timedelta(seconds=n)).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "session": session,
        "symbol": sym,
        "trade_price": 100.0,
        "trade_time": trade_time.strftime("%Y-%m-%dT%H:%M:%SZ"),
        "tauric_price": t_price,
        "tauric_time": (trade_time - timedelta(seconds=30)).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "tauric_stale": flag,
        "tauric_age_s": 30,
        "tauric_has_mcap": True,
        "alpaca_route_price": a_price,
    }


def _write(tmp_path, lines):
    p = tmp_path / "q.jsonl"
    p.write_text("\n".join(json.dumps(x) for x in lines) + "\n", encoding="utf-8")
    return [str(p)]


def _lines(days, wrong=0):
    """100 lines in total: 10 per symbol per day over the given days (5 days x 2 sym x 10)."""
    out = []
    for day in days:
        for sym in SYMS:
            for n in range(10):
                out.append(_line(day, sym, n=n))
    for i in range(wrong):
        out[i] = _line(days[0], SYMS[0], stale_right=False, n=i)
        out[i]["tauric_stale"] = True  # fresh quote flagged stale: wrong
    return out


def test_score_e2_rules(tmp_path):
    days = [1, 2, 3, 4, 7]  # five weekdays in Dec 2026
    r = score_e2(_write(tmp_path, _lines(days, wrong=1)), 900, SYMS)
    assert r["metrics"]["n_sessions"] == 5 and r["metrics"]["n_scored_lines"] == 100
    assert r["metrics"]["tauric_median_err_bp"] == pytest.approx(1.0)
    assert r["metrics"]["alpaca_route_median_err_bp"] == pytest.approx(3.0)
    assert r["metrics"]["stale_correct_share"] == pytest.approx(0.99)
    assert r["verdicts"][0]["pass"] is True

    r = score_e2(_write(tmp_path, _lines(days, wrong=2)), 900, SYMS)
    assert r["metrics"]["stale_correct_share"] == pytest.approx(0.98)
    assert r["verdicts"][0]["pass"] is False

    r = score_e2(_write(tmp_path, _lines(days[:4])), 900, SYMS)
    assert r["verdicts"][0]["pass"] is None
    assert r["verdicts"][0]["reason"] == "need 5 sessions"


def test_score_e2_fails_when_alpaca_route_is_closer(tmp_path):
    lines = _lines([1, 2, 3, 4, 7])
    for ln in lines:
        ln["tauric_price"], ln["alpaca_route_price"] = 100.05, 100.01
    assert score_e2(_write(tmp_path, lines), 900, SYMS)["verdicts"][0]["pass"] is False


@pytest.mark.parametrize("symbols", [None, []])
def test_score_e2_needs_symbol_list(tmp_path, symbols):
    r = score_e2(_write(tmp_path, _lines([1, 2, 3, 4, 7])), 900, symbols)
    assert r["verdicts"][0]["pass"] is None
    assert r["verdicts"][0]["reason"] == "no symbol list configured"


def test_score_e2_incomplete_coverage_is_not_a_pass(tmp_path):
    lines = [
        ln for ln in _lines([1, 2, 3, 4, 7]) if not (ln["symbol"] == "BBB" and "12-07" in ln["ts"])
    ]
    r = score_e2(_write(tmp_path, lines), 900, SYMS)
    assert r["verdicts"][0]["pass"] is None
    assert r["verdicts"][0]["reason"] == "incomplete coverage"
    # a configured symbol that never appears also blocks a pass
    r = score_e2(_write(tmp_path, _lines([1, 2, 3, 4, 7])), 900, SYMS + ["CCC"])
    assert r["verdicts"][0]["reason"] == "incomplete coverage"


def test_score_e2_missing_tauric_price_is_a_fail_not_a_pass(tmp_path):
    lines = _lines([1, 2, 3, 4, 7])
    for ln in lines:
        if ln["symbol"] == "BBB":
            ln["tauric_price"] = None
    r = score_e2(_write(tmp_path, lines), 900, SYMS)
    assert r["verdicts"][0]["pass"] is False
    assert r["metrics"]["tauric_coverage_share"] == pytest.approx(0.5)


def test_score_e2_tauric_missing_on_9_of_10_snapshots_is_not_a_pass(tmp_path):
    lines = _lines([1, 2, 3, 4, 7])
    for i, ln in enumerate(lines):
        if i % 10:  # every symbol keeps one good line per day, the other nine lack Tauric
            ln["tauric_price"] = ln["tauric_time"] = ln["tauric_stale"] = None
    r = score_e2(_write(tmp_path, lines), 900, SYMS)
    assert r["verdicts"][0]["pass"] is False
    assert "Tauric quote missing on 90" in r["verdicts"][0]["reason"]
    assert r["metrics"]["tauric_coverage_share"] == pytest.approx(0.1)


def test_score_e2_null_stale_is_a_tauric_failure(tmp_path):
    lines = _lines([1, 2, 3, 4, 7])
    lines[0]["tauric_stale"] = None
    lines[1]["tauric_stale"] = None
    r = score_e2(_write(tmp_path, lines), 900, SYMS)
    assert r["metrics"]["tauric_coverage_share"] == pytest.approx(0.98)
    assert r["metrics"]["stale_correct_share"] == pytest.approx(0.98)
    assert r["verdicts"][0]["pass"] is False


def test_score_e2_missing_reference_price_is_not_checked(tmp_path):
    lines = _lines([1, 2, 3, 4, 7])
    for ln in lines[:2]:
        ln["trade_price"] = None
    r = score_e2(_write(tmp_path, lines), 900, SYMS)
    assert r["verdicts"][0]["pass"] is None
    assert r["verdicts"][0]["reason"] == "reference price missing"


def test_quote_snapshot_notes_failures_and_warns(capsys):
    def boom(_):
        raise RuntimeError("down")

    src = Sources(tauric=FakeTauric(fail=True), alpaca=FakeAlpaca(), latest_trades=boom)
    line = quote_snapshot(src, ["LH"], NOW, CallBudget(10))[0]
    assert "latest trades failed" in line["note"] and "tauric quotes failed" in line["note"]
    err = capsys.readouterr().err
    assert "latest trades failed" in err and "tauric quotes failed" in err


def test_snapshot_cli_exits_1_when_every_trade_fails(monkeypatch, tmp_path):
    import argparse

    from scripts.evals import _sources, data_source_eval

    def boom(_):
        raise RuntimeError("down")

    src = Sources(tauric=FakeTauric([]), alpaca=FakeAlpaca(), latest_trades=boom)
    monkeypatch.setattr(_sources, "build_sources", lambda budget: src)
    monkeypatch.setattr(_sources, "load_config", lambda: {"e2": {"symbols": ["LH"]}})
    args = argparse.Namespace(what="quotes", max_calls=10, out_dir=str(tmp_path))
    assert data_source_eval._run_snapshot(args) == 1


def test_snapshot_cli_exits_1_when_odds_requested_but_none_written(monkeypatch, tmp_path):
    import argparse

    from scripts.evals import _sources, data_source_eval

    class NoOdds(FakeOdds):
        def fetch_topic(self, topic, now, cfg=None):
            return {"odds": [], "notes": [], "dropped": 0, "unavailable": ["kalshi"]}

    src = Sources(event_odds=NoOdds())
    monkeypatch.setattr(_sources, "build_sources", lambda budget: src)
    monkeypatch.setattr(_sources, "load_config", lambda: {"e2": {"symbols": ["LH"]}})
    args = argparse.Namespace(what="odds", max_calls=10, out_dir=str(tmp_path))
    assert data_source_eval._run_snapshot(args) == 1


def test_snapshot_cli_exits_0_when_data_present(monkeypatch, tmp_path):
    import argparse

    from scripts.evals import _sources, data_source_eval

    monkeypatch.setattr(_sources, "build_sources", lambda budget: _sources_ok())
    monkeypatch.setattr(_sources, "load_config", lambda: {"e2": {"symbols": ["LH"]}})
    args = argparse.Namespace(what="quotes", max_calls=10, out_dir=str(tmp_path))
    assert data_source_eval._run_snapshot(args) == 0


def _sources_ok():
    return _sources()


def test_score_e2_ignores_closed_for_stale(tmp_path):
    lines = _lines([1, 2, 3, 4, 7])
    for day in (1, 2, 3, 4, 7):
        for n in range(30):
            bad = _line(day, "AAA", session="closed", n=n)
            bad["tauric_stale"] = True  # wrong, but the market was closed
            lines.append(bad)
    r = score_e2(_write(tmp_path, lines), 900, SYMS)
    assert r["metrics"]["stale_correct_share"] == pytest.approx(1.0)
    assert r["metrics"]["n_scored_lines"] == 100
    assert r["verdicts"][0]["pass"] is True


def test_score_e2_real_stale_quote_flagged_stale_is_right(tmp_path):
    lines = _lines([1, 2, 3, 4, 7])
    for ln in lines:
        ln["tauric_time"] = "2026-11-01T00:00:00Z"  # an hours-old quote
        ln["tauric_stale"] = True
    r = score_e2(_write(tmp_path, lines), 900, SYMS)
    assert r["metrics"]["stale_correct_share"] == pytest.approx(1.0)


def test_budget_exhausted_propagates_from_quote_snapshot():
    with pytest.raises(BudgetExhausted):
        quote_snapshot(
            Sources(latest_trades=lambda s: (_ for _ in ()).throw(BudgetExhausted("x"))),
            ["LH"],
            NOW,
            CallBudget(1),
        )


def test_cli_defaults():
    from scripts.evals.data_source_eval import build_parser

    snap = build_parser().parse_args(["snapshot"])
    assert snap.what == "all" and snap.out_dir == "evals-data/snapshots"
    score = build_parser().parse_args(["e2-score"])
    assert score.glob == "evals-data/snapshots/quotes/*.jsonl" and score.out_dir == "reports"
