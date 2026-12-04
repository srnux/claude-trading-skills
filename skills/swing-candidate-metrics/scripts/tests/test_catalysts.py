"""Catalyst check: news is searched by company name, never by ticker alone."""

from __future__ import annotations

import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import catalysts  # noqa: E402
from _data_routes import RoutedResult, Router  # noqa: E402


def _bars(closes, start="2026-11-02"):
    """Ascending weekday rows from ``start``."""
    from datetime import date, timedelta

    day = date.fromisoformat(start)
    rows = []
    for close in closes:
        while day.weekday() >= 5:
            day += timedelta(days=1)
        rows.append({"date": day.isoformat(), "close": float(close)})
        day += timedelta(days=1)
    return rows


# 2026-11-02 Mon .. : the jump of +5% lands on 2026-11-04.
BARS = _bars([100, 100.5, 105.5, 105.6, 105.7])


def _article(title, published_at, publisher="Barchart"):
    return {"article": {"title": title, "publisher": publisher, "published_at": published_at}}


class FakeRouter:
    def __init__(self, articles=None, source="tauric", notes=None, profiles=None):
        self.articles = articles or []
        self.source = source
        self.notes = notes or []
        self.calls = []
        self.profiles = profiles

    def fetch(self, capability, *args, **kw):
        self.calls.append((capability, args, kw))
        if capability == "profile":
            return self.profiles(*args)
        data = self.articles or None
        return RoutedResult(data, self.source if data else None, list(self.notes))


def test_queries_use_company_name_not_ticker():
    router = FakeRouter([_article("Labcorp beats", "2026-11-04T12:00:00Z")])
    out = catalysts.find_catalysts("LH", "Labcorp Holdings Inc.", BARS, router)
    queries = [args[0] for cap, args, _ in router.calls if cap == "news"]
    assert queries and all(q == "Labcorp" for q in queries)
    assert not any(re.search(r"\bLH\b", q) for q in queries)
    assert out[0]["status"] == "found"
    assert out[0]["headline"] == "Labcorp beats"
    assert out[0]["publisher"] == "Barchart"


def test_search_window_is_session_and_day_after():
    router = FakeRouter([_article("x", "2026-11-04T12:00:00Z")])
    catalysts.find_catalysts("LH", "Labcorp", BARS, router)
    kw = router.calls[0][2]
    assert kw["since"] == "2026-11-04" and kw["until"] == "2026-11-05"


def test_no_catalyst_lists_searches():
    router = FakeRouter(notes=["tauric: empty"])
    out = catalysts.find_catalysts("LH", "Labcorp", BARS, router)
    assert len(out) == 1 and out[0]["status"] == "none"
    assert out[0]["date"] == "2026-11-04"
    assert out[0]["move_pct"] == 4.98
    assert out[0]["searches"][0]["query"] == "Labcorp"
    assert out[0]["searches"][0]["searched"] is True
    assert out[0]["headline"] is None


def test_publication_after_move_flagged():
    late = _article("Labcorp later story", "2026-11-09T08:00:00Z")
    out = catalysts.find_catalysts("LH", "Labcorp", BARS, FakeRouter([late]))
    assert out[0]["after_move"] is True
    inside = _article("Labcorp same day", "2026-11-05T08:00:00Z")
    out = catalysts.find_catalysts("LH", "Labcorp", BARS, FakeRouter([late, inside]))
    assert out[0]["after_move"] is False
    assert out[0]["headline"] == "Labcorp same day"


def test_news_not_configured_is_not_no_catalyst():
    router = FakeRouter(notes=["tauric: not_configured"])
    out = catalysts.find_catalysts("LH", "Labcorp", BARS, router)
    assert out[0]["status"] == "none"
    assert out[0]["searches"][0]["searched"] is False
    assert "not searched" in out[0]["note"]
    assert "no catalyst" not in out[0]["note"].lower()


def test_company_name_from_profile_route():
    tauric_calls, fmp_calls = [], []

    def tauric(symbol):
        tauric_calls.append(symbol)
        return {"Z": "Zeta Corp"}.get(symbol)

    def fmp(symbol):
        fmp_calls.append(symbol)
        return {"Y": "Yankee Inc."}.get(symbol)

    router = Router({"tauric": tauric, "fmp": fmp}, env={})
    assert catalysts.resolve_company_name("Z", None, router)[:2] == ("Zeta Corp", "tauric")
    assert catalysts.resolve_company_name("Y", None, router)[:2] == ("Yankee Inc.", "fmp")
    name, source, note = catalysts.resolve_company_name("Q", None, router)
    assert (name, source) == ("Q", "ticker") and "unreliable" in note
    assert catalysts.resolve_company_name("Q", "Known Co", router)[:2] == ("Known Co", "given")


def test_ticker_last_resort_marks_unreliable():
    def no_profile(symbol):
        return RoutedResult(None, None, [])

    router = FakeRouter([_article("x", "2026-11-04T12:00:00Z")], profiles=no_profile)
    out = catalysts.find_catalysts("LH", None, BARS, router)
    assert router.calls[0][0] == "profile"
    assert out[0]["unreliable"] is True
    assert "ticker" in out[0]["note"]


def test_clean_name_strips_legal_suffixes():
    assert catalysts.clean_company_name("Labcorp Holdings Inc.") == "Labcorp"
    assert catalysts.clean_company_name("Siemens AG") == "Siemens"
    assert catalysts.clean_company_name("Holdings Inc") == "Holdings"
    assert catalysts.clean_company_name("Shell plc") == "Shell"


def test_small_moves_and_missing_inputs():
    flat = _bars([100, 100.5, 101, 101.2])
    assert catalysts.find_catalysts("LH", "Labcorp", flat, FakeRouter()) == []
    assert catalysts.find_catalysts("LH", "Labcorp", [], None) == []
    assert catalysts.find_catalysts("LH", "Labcorp", BARS, None) == []


def test_search_error_is_a_note_not_a_crash():
    class Boom:
        def fetch(self, *a, **k):
            raise RuntimeError("boom")

    out = catalysts.find_catalysts("LH", "Labcorp", BARS, Boom())
    assert out[0]["status"] == "none" and out[0]["searches"][0]["searched"] is False


def test_lookback_limits_moves():
    bars = _bars([100, 110, 100, 110, 100, 100, 100])
    out = catalysts.find_catalysts("LH", "Labcorp", bars, FakeRouter(), lookback=2)
    assert out == []


def test_market_data_routes_news_and_profile():
    import metrics
    from fakes import FakeClient, FakeTauric

    class NewsTauric(FakeTauric):
        def news_search(self, query, since=None, until=None, limit=10):
            self.calls.append(("news", query, since, until))
            return [_article("Labcorp up", "2026-11-04T10:00:00Z")]

    tauric = NewsTauric(profile={"LH": {"instrument": {"name": "Labcorp Holdings Inc."}}})
    data = metrics.MarketData(FakeClient({}), tauric=tauric, fmp_enabled=False)
    out = catalysts.find_catalysts("LH", None, BARS, data)
    assert out[0]["status"] == "found"
    assert ("news", "Labcorp", "2026-11-04", "2026-11-05") in tauric.calls
    bare = metrics.MarketData(FakeClient({}), tauric=None, fmp_enabled=False)
    out = catalysts.find_catalysts("LH", "Labcorp", BARS, bare)
    assert out[0]["searches"][0]["searched"] is False
