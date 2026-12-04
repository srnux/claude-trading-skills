"""Per-capability source routing (vendored ``_data_routes.py``).

The tests load the generated copy in the vcp-screener skill. Sources are plain fakes; a
fake raises an exception carrying ``.kind`` the way ``TauricError`` does.
"""

from __future__ import annotations

import importlib.util
import pathlib
import sys

import pytest

REPO_ROOT = pathlib.Path(__file__).resolve().parents[2]
VCP_SCRIPTS = REPO_ROOT / "skills" / "vcp-screener" / "scripts"


class KindError(Exception):
    def __init__(self, kind):
        super().__init__(kind)
        self.kind = kind


@pytest.fixture
def routes():
    path = VCP_SCRIPTS / "_data_routes.py"
    sys.modules.pop("_data_routes_under_test", None)
    spec = importlib.util.spec_from_file_location("_data_routes_under_test", str(path))
    module = importlib.util.module_from_spec(spec)
    sys.modules["_data_routes_under_test"] = module
    spec.loader.exec_module(module)
    return module


class Fake:
    def __init__(self, result=None, exc=None):
        self.result = result
        self.exc = exc
        self.calls = []

    def __call__(self, *args, **kw):
        self.calls.append((args, kw))
        if self.exc is not None:
            raise self.exc
        return self.result


def test_default_chain_quotes_tauric_first(routes):
    assert routes.DEFAULT_ROUTES["quotes"] == ("tauric", "alpaca", "fmp")
    assert routes.resolve_chain("quotes", {}) == ("tauric", "alpaca", "fmp")
    assert routes.DEFAULT_ROUTES["bars_levels"] == ("alpaca", "fmp", "tauric")
    assert routes.DEFAULT_ROUTES["bars_returns"] == ("tauric", "fmp", "alpaca")
    assert routes.DEFAULT_ROUTES["news"] == ("tauric",)
    assert routes.DEFAULT_ROUTES["event_odds"] == ("kalshi", "polymarket")
    assert routes.DEFAULT_ROUTES["eu_bars"] == ("yfinance",)
    assert routes.DEFAULT_ROUTES["fx_eurusd"] == ("fx",)


def test_env_override_parses_and_validates(routes, capsys):
    env = {"MARKET_DATA_ROUTES": "quotes=alpaca, fmp ; bars_returns=fmp"}
    assert routes.resolve_chain("quotes", env) == ("alpaca", "fmp")
    assert routes.resolve_chain("bars_returns", env) == ("fmp",)
    assert routes.resolve_chain("profile", env) == ("tauric", "fmp")
    for bad in ("quotes=nosuch", "nosuchcap=fmp", "quotes", "quotes="):
        with pytest.raises(SystemExit) as exc:
            routes.resolve_chain("quotes", {"MARKET_DATA_ROUTES": bad})
        assert exc.value.code == 2
    assert "MARKET_DATA_ROUTES" in capsys.readouterr().err


def test_market_data_source_fmp_forces_fmp_for_bars_and_quotes(routes):
    env = {"MARKET_DATA_SOURCE": "fmp", "MARKET_DATA_ROUTES": "quotes=tauric;news=tauric"}
    for cap in ("bars_levels", "bars_returns", "quotes"):
        assert routes.resolve_chain(cap, env) == ("fmp",)
    assert routes.resolve_chain("news", env) == ("tauric",)
    assert routes.resolve_chain("profile", env) == ("tauric", "fmp")


def test_empty_answer_falls_back_with_note(routes):
    t, a = Fake(result=None), Fake(result={"price": 1})
    res = routes.Router({"tauric": t, "alpaca": a}, env={}).fetch("quotes", "AAPL")
    assert res.data == {"price": 1}
    assert res.source == "alpaca"
    assert res.notes == ["tauric: empty"]


def test_no_data_stops_chain(routes):
    t, a = Fake(exc=KindError("no_data")), Fake(result={"price": 1})
    res = routes.Router({"tauric": t, "alpaca": a}, env={}).fetch("quotes", "AAPL")
    assert res.data is None and res.source is None
    assert res.notes == ["tauric: no_data"]
    assert a.calls == []
    inv = routes.Router({"tauric": Fake(exc=KindError("invalid")), "alpaca": a}, env={})
    assert inv.fetch("quotes", "AAPL").notes == ["tauric: invalid"]
    assert a.calls == []


def test_fallback_kinds_continue_and_unknown_exceptions_propagate(routes):
    for kind in sorted(routes.FALLBACK_KINDS):
        a = Fake(result=1)
        res = routes.Router({"tauric": Fake(exc=KindError(kind)), "alpaca": a}, env={}).fetch(
            "quotes", "AAPL"
        )
        assert res.source == "alpaca" and res.notes == [f"tauric: {kind}"]
    boom = Fake(exc=RuntimeError("bug"))
    with pytest.raises(RuntimeError):
        routes.Router({"tauric": boom}, env={}).fetch("quotes", "AAPL")


def test_quota_opens_circuit_for_rest_of_run(routes):
    for kind in ("quota", "rate_limited"):
        t, a = Fake(exc=KindError(kind)), Fake(result=1)
        router = routes.Router({"tauric": t, "alpaca": a}, env={})
        first = router.fetch("quotes", "AAPL")
        second = router.fetch("quotes", "MSFT")
        assert len(t.calls) == 1
        assert first.notes == [f"tauric: {kind}"]
        assert second.notes == ["tauric: skipped (circuit open)"]
        assert second.source == "alpaca"
    # A plain unavailable does not open the circuit.
    t = Fake(exc=KindError("unavailable"))
    router = routes.Router({"tauric": t, "alpaca": Fake(result=1)}, env={})
    router.fetch("quotes", "AAPL")
    router.fetch("quotes", "MSFT")
    assert len(t.calls) == 2


def test_non_us_symbol_skips_tauric(routes):
    assert routes.is_tauric_symbol("AAPL") and routes.is_tauric_symbol("BRK-B")
    for sym in ("RHM.DE", "^GSPC", "", "aapl"):
        assert not routes.is_tauric_symbol(sym)
    for sym in ("RHM.DE", "^GSPC"):
        t, a = Fake(result=1), Fake(result=2)
        res = routes.Router({"tauric": t, "alpaca": a}, env={}).fetch("quotes", sym)
        assert t.calls == []
        assert res.source == "alpaca"
        assert res.notes == ["tauric: skipped (non-US symbol)"]
    # news is searched by company name, so the symbol guard does not apply.
    t = Fake(result=["x"])
    res = routes.Router({"tauric": t}, env={}).fetch("news", "Deutsche Lufthansa")
    assert res.source == "tauric" and len(t.calls) == 1


def test_all_sources_fail_returns_none_with_all_notes(routes):
    sources = {
        "tauric": Fake(exc=KindError("not_configured")),
        "alpaca": Fake(exc=KindError("unavailable")),
        "fmp": Fake(result=None),
    }
    res = routes.Router(sources, env={}).fetch("quotes", "AAPL")
    assert res.data is None and res.source is None
    assert res.notes == ["tauric: not_configured", "alpaca: unavailable", "fmp: empty"]


def test_missing_source_is_noted_and_skipped(routes):
    res = routes.Router({"fmp": Fake(result=3)}, env={}).fetch("quotes", "AAPL")
    assert res.source == "fmp"
    assert res.notes == ["tauric: not_configured", "alpaca: not_configured"]


def test_parallel_capability_is_not_chained(routes):
    assert "event_odds" in routes.PARALLEL_CAPABILITIES
    router = routes.Router({"kalshi": Fake(result=1), "polymarket": Fake(result=2)}, env={})
    with pytest.raises(ValueError):
        router.fetch("event_odds", "fed")


def test_unknown_capability_raises(routes):
    with pytest.raises(ValueError):
        routes.Router({}, env={}).fetch("nosuch", "x")
