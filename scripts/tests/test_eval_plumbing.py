"""Tests for the data-source eval runner plumbing. No network."""

import json
import os
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from scripts.evals import _sources  # noqa: E402
from scripts.evals._report import usd, write_report  # noqa: E402
from scripts.evals._sources import (  # noqa: E402
    BudgetExhausted,
    CallBudget,
    alpaca_latest_trades,
    build_sources,
    fmp_only,
    load_config,
)


class FakeFx:
    rate = 1.0838
    as_of = "2026-12-04T12:00:00Z"
    source = "pinned"


def test_budget_stops_at_limit():
    b = CallBudget(2)
    b.spend()
    b.spend()
    with pytest.raises(BudgetExhausted):
        b.spend()
    assert b.used == 2
    assert b.remaining == 0


def test_build_sources_without_keys_reports_not_configured(monkeypatch):
    for k in ("TAURIC_API_KEY", "FMP_API_KEY", "ALPACA_API_KEY", "ALPACA_SECRET_KEY"):
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setenv("TRADINGAGENTS_HOME", str(Path(__file__).parent / "_no_such_dir"))
    s = build_sources(CallBudget(5))
    assert s.tauric is None
    assert s.alpaca is None
    assert s.fmp is None
    assert s.latest_trades is None
    assert "tauric: not configured" in s.notes
    assert "fmp: not configured" in s.notes
    assert "alpaca: not configured" in s.notes


def test_fmp_only_restores_routes(monkeypatch):
    monkeypatch.setenv("MARKET_DATA_ROUTES", "quotes=alpaca")
    with fmp_only():
        assert os.environ["MARKET_DATA_ROUTES"].startswith("bars_levels=fmp")
    assert os.environ["MARKET_DATA_ROUTES"] == "quotes=alpaca"
    monkeypatch.delenv("MARKET_DATA_ROUTES")
    with fmp_only():
        assert "MARKET_DATA_ROUTES" in os.environ
    assert "MARKET_DATA_ROUTES" not in os.environ


def test_latest_trades_parses_and_hides_key(monkeypatch):
    monkeypatch.setenv("ALPACA_API_KEY", "KEYID123456")
    monkeypatch.setenv("ALPACA_SECRET_KEY", "SECRETVALUE789")

    def ok(url, headers, timeout):
        assert "symbols=LH" in url
        assert headers["APCA-API-KEY-ID"] == "KEYID123456"
        assert timeout == 30
        return {"trades": {"LH": {"p": 381.4, "t": "2026-12-04T17:32:06Z"}}}

    assert alpaca_latest_trades(["LH"], http_get=ok) == {
        "LH": {"price": 381.4, "time": "2026-12-04T17:32:06Z"}
    }

    def boom(url, headers, timeout):
        raise RuntimeError("bad request with SECRETVALUE789 and KEYID123456")

    with pytest.raises(RuntimeError) as exc:
        alpaca_latest_trades(["LH"], http_get=boom)
    assert "SECRETVALUE789" not in str(exc.value)
    assert "KEYID123456" not in str(exc.value)


def test_config_loads_on_as_string():
    assert "ON" in load_config()["e5"]["tickers"]


def test_write_report_markdown_has_meaning_and_verdict(tmp_path):
    result = {
        "metrics": {"median_abs_bp": 1.2},
        "verdicts": [
            {"name": "tauric bars", "pass": True, "decides": "Tauric stays in bars_returns"}
        ],
        "not_checked": ["XYZ"],
    }
    expl = {"median_abs_bp": "typical close difference in basis points (1 bp = 0.01%)"}
    jpath, mpath = write_report("e1", result, expl, out_dir=tmp_path, today="2026-12-04")
    assert Path(jpath).name == "data_source_eval_e1_2026-12-04.json"
    md = Path(mpath).read_text(encoding="utf-8")
    assert "typical close difference" in md
    assert "Tauric stays in bars_returns" in md
    assert "XYZ" in md
    assert json.loads(Path(jpath).read_text(encoding="utf-8"))["metrics"] == {"median_abs_bp": 1.2}


def test_usd_formats_with_eur():
    assert usd(182.4, FakeFx()) == "$182.40 (€168.30)"
    assert usd(182.4, None) == "$182.40"


def test_proxy_spends_per_method_and_forwards_private():
    class C:
        attr = 5

        def pub(self):
            return 1

        def _priv(self):
            return 2

    b = CallBudget(3)
    p = _sources._BudgetProxy(C(), b)
    assert p.pub() == 1
    assert p._priv() == 2
    assert p.attr == 5
    assert b.used == 2
