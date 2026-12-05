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


def _article(title, published_at, publisher="Barchart", instruments=None, summary=None):
    """A news item; ``instruments``/``summary`` add Tauric-style annotations."""
    art = {"title": title, "publisher": publisher, "published_at": published_at}
    if instruments is not None or summary is not None:
        art["annotations"] = {"instruments": instruments or [], "summary": summary or []}
    return {"article": art}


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


def test_single_word_company_name_warns_of_unrelated_matches():
    router = FakeRouter([_article("Gap shares jump", "2026-11-04T12:00:00Z")])
    out = catalysts.find_catalysts("GAP", "Gap Inc.", BARS, router)
    assert out[0]["status"] == "found"
    assert "single word 'Gap'" in out[0]["note"]
    assert "unrelated" in out[0]["note"]
    tagged = FakeRouter(
        [_article("Gap shares jump", "2026-11-04T12:00:00Z", instruments=["security:GAP"])]
    )
    assert catalysts.find_catalysts("GAP", "Gap Inc.", BARS, tagged)[0]["note"] is None


def test_multi_word_company_name_has_no_single_word_note():
    router = FakeRouter([_article("Motorola Solutions beats", "2026-11-04T12:00:00Z")])
    out = catalysts.find_catalysts("MSI", "Motorola Solutions Inc.", BARS, router)
    assert out[0]["note"] is None


def test_search_window_is_session_and_next_trading_day():
    router = FakeRouter([_article("Labcorp x", "2026-11-04T12:00:00Z")])
    catalysts.find_catalysts("LH", "Labcorp", BARS, router)
    kw = router.calls[0][2]
    assert kw["since"] == "2026-11-04T00:00:00Z" and kw["until"] == "2026-11-05T23:59:59Z"


def test_search_window_is_timezone_aware_instants():
    """Tauric refuses a bare date: start/end must be ISO 8601 instants with an offset."""
    from datetime import datetime

    router = FakeRouter([_article("Labcorp x", "2026-11-04T12:00:00Z")])
    catalysts.find_catalysts("LH", "Labcorp", BARS, router)
    for key in ("since", "until"):
        value = router.calls[0][2][key]
        assert "T" in value, value
        assert datetime.fromisoformat(value.replace("Z", "+00:00")).tzinfo is not None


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


def test_rejected_search_is_not_reported_as_missing_source():
    """A source that refused the request was configured: say it failed, and why."""
    router = FakeRouter(notes=["tauric: invalid"])
    out = catalysts.find_catalysts("LH", "Labcorp", BARS, router)
    note = out[0]["note"]
    assert out[0]["status"] == "none"
    assert out[0]["searches"][0]["searched"] is False
    assert "no news source available" not in note
    assert "tauric: invalid" in note
    assert "failed" in note


def test_search_exception_is_reported_as_failed():
    class Boom:
        def fetch(self, *a, **k):
            raise RuntimeError("boom")

    out = catalysts.find_catalysts("LH", "Labcorp", BARS, Boom())
    assert "no news source available" not in out[0]["note"]
    assert "search failed (RuntimeError)" in out[0]["note"]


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

    router = FakeRouter([_article("Labcorp x", "2026-11-04T12:00:00Z")], profiles=no_profile)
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
        def news_search(self, query, since=None, until=None, limit=10, **filters):
            self.calls.append(("news", query, since, until))
            self.calls.append(("filters", filters))
            return [_article("Labcorp up", "2026-11-04T10:00:00Z")]

    tauric = NewsTauric(profile={"LH": {"instrument": {"name": "Labcorp Holdings Inc."}}})
    data = metrics.MarketData(FakeClient({}), tauric=tauric, fmp_enabled=False)
    out = catalysts.find_catalysts("LH", None, BARS, data)
    assert out[0]["status"] == "found"
    assert ("news", "Labcorp", "2026-11-04T00:00:00Z", "2026-11-05T23:59:59Z") in tauric.calls
    assert ("filters", {"instrument": "security:LH"}) in tauric.calls
    bare = metrics.MarketData(FakeClient({}), tauric=None, fmp_enabled=False)
    out = catalysts.find_catalysts("LH", "Labcorp", BARS, bare)
    assert out[0]["searches"][0]["searched"] is False


def test_friday_move_searches_through_monday():
    bars = _bars([100, 100, 100, 100, 106, 106], start="2026-11-02")
    assert bars[4]["date"] == "2026-11-06"  # Friday
    router = FakeRouter([_article("Labcorp x", "2026-11-09T12:00:00Z")])
    out = catalysts.find_catalysts("LH", "Labcorp", bars, router)
    kw = router.calls[0][2]
    assert kw["since"] == "2026-11-06T00:00:00Z" and kw["until"] == "2026-11-09T23:59:59Z"
    assert out[0]["after_move"] is False
    router = FakeRouter([_article("Labcorp x", "2026-11-10T01:00:00Z")])
    assert catalysts.find_catalysts("LH", "Labcorp", bars, router)[0]["after_move"] is True


def test_search_cap_keeps_largest_moves():
    closes = [100.0]
    for i in range(14):  # alternating moves, sizes 3.0 .. 4.3 percent
        closes.append(closes[-1] * (1 + (3 + i * 0.1) / 100 * (1 if i % 2 == 0 else -1)))
    bars = _bars(closes)
    router = FakeRouter(notes=["tauric: empty"])
    out = catalysts.find_catalysts("LH", "Labcorp", bars, router)
    assert len(out) == 14
    assert len([c for c in router.calls if c[0] == "news"]) == 12
    skipped = [e for e in out if not e["searches"][0]["searched"]]
    assert len(skipped) == 2
    assert all("cap of 12" in e["note"] for e in skipped)
    assert sorted(abs(e["move_pct"]) for e in skipped) == [3.0, 3.1]


def test_not_configured_stops_after_first_call():
    bars = _bars([100, 104, 100, 105, 100])
    router = FakeRouter(notes=["tauric: not_configured"])
    out = catalysts.find_catalysts("LH", "Labcorp", bars, router)
    assert len(out) == 4
    assert len([c for c in router.calls if c[0] == "news"]) == 1
    assert all(not e["searches"][0]["searched"] for e in out)
    assert all("not searched" in e["note"] for e in out)
    assert "not_configured" in out[0]["note"] or "not searched" in out[0]["note"]


# --- relevance: the article must be about this company ---------------------------------

T = "2026-11-04T12:00:00Z"


def test_search_is_filtered_by_instrument_tag():
    router = FakeRouter([_article("Labcorp up", T)])
    catalysts.find_catalysts("LH", "Labcorp", BARS, router)
    assert router.calls[0][2]["instrument"] == "security:LH"
    router = FakeRouter([_article("Berkshire up", T)])
    catalysts.find_catalysts("BRK-B", "Berkshire Hathaway", BARS, router)
    assert router.calls[0][2]["instrument"] == "security:BRK.B"


def test_non_us_ticker_has_no_instrument_filter():
    router = FakeRouter([_article("Rheinmetall up", T)])
    catalysts.find_catalysts("RHM.DE", "Rheinmetall AG", BARS, router)
    assert "instrument" not in router.calls[0][2]


def test_unrelated_articles_are_dropped():
    """Articles about other companies (other tag, name absent) never become the catalyst."""
    idexx = _article(
        "IDEXX Laboratories shares sold",
        T,
        instruments=["security:IDXX"],
        summary=["Verdence reduced its stake in IDEXX."],
    )
    lilly = _article("Eli Lilly is about to report earnings", T)
    out = catalysts.find_catalysts("LH", "Labcorp", BARS, FakeRouter([idexx, lilly]))
    assert out[0]["status"] == "none"
    assert out[0]["headline"] is None
    assert out[0]["searches"][0]["results"] == 2
    assert out[0]["searches"][0]["dropped"] == 2
    assert "2 results not about Labcorp dropped" in out[0]["note"]


def test_tagged_but_unnamed_article_is_doubtful_not_picked():
    """A wrong tag (Lufthansa is also 'LH') is caught by the name check."""
    westjet = _article(
        "WestJet Aviation Warning Echoes Lufthansa, Ryanair",
        T,
        instruments=["security:AAL", "security:FR", "security:LH"],
        summary=["WestJet warned on fuel costs."],
    )
    out = catalysts.find_catalysts("LH", "Labcorp", BARS, FakeRouter([westjet]))
    assert out[0]["status"] == "none"
    assert "doubtful" in out[0]["note"]
    assert "WestJet Aviation Warning" in out[0]["note"]


def test_single_company_article_preferred_over_roundup():
    roundup = _article(
        "Stocks making the biggest moves: Wendy's, Labcorp & more",
        T,
        instruments=["security:WEN", "security:LH", "security:FFIV"],
    )
    own = _article("Labcorp raises guidance", T, instruments=["security:LH"])
    out = catalysts.find_catalysts("LH", "Labcorp", BARS, FakeRouter([roundup, own]))
    assert out[0]["headline"] == "Labcorp raises guidance"
    assert out[0]["match"] == "company"
    assert out[0]["note"] is None


def test_roundup_is_used_when_it_is_the_only_match():
    roundup = _article(
        "Stocks making the biggest moves midday",
        T,
        instruments=["security:WEN", "security:LH", "security:FFIV"],
        summary=["Labcorp advanced 10% after raising guidance."],
    )
    out = catalysts.find_catalysts("LH", "Labcorp", BARS, FakeRouter([roundup]))
    assert out[0]["status"] == "found"
    assert out[0]["match"] == "roundup"
    assert "3 companies" in out[0]["note"]


def test_name_in_summary_counts_as_named():
    art = _article(
        "Diagnostics stock trades up, here is why",
        T,
        instruments=["security:LH"],
        summary=["Shares of Labcorp's parent rose after results."],
    )
    out = catalysts.find_catalysts("LH", "Labcorp", BARS, FakeRouter([art]))
    assert out[0]["status"] == "found" and out[0]["match"] == "company"


def test_ticker_in_headline_counts_as_named():
    for title in ("Quest and peers rally (LH)", "Lab stocks: NYSE:LH beats", "$LH jumps"):
        art = _article(title, T, instruments=["security:LH"])
        out = catalysts.find_catalysts("LH", "Labcorp", BARS, FakeRouter([art]))
        assert out[0]["status"] == "found", title
    plain = _article("LH Group raises outlook", T, instruments=["security:LH"])
    assert (
        catalysts.find_catalysts("LH", "Labcorp", BARS, FakeRouter([plain]))[0]["status"] == "none"
    )


def test_name_match_is_whole_word_and_case_insensitive():
    ok = _article("LABCORP's quarter", T)
    assert catalysts.find_catalysts("LH", "Labcorp", BARS, FakeRouter([ok]))[0]["status"] == "found"
    bad = _article("Labcorporation of Mars", T)
    assert catalysts.find_catalysts("LH", "Labcorp", BARS, FakeRouter([bad]))[0]["status"] == "none"


def test_untagged_article_naming_company_is_a_name_match():
    out = catalysts.find_catalysts(
        "LH", "Labcorp", BARS, FakeRouter([_article("Labcorp beats", T)])
    )
    assert out[0]["status"] == "found" and out[0]["match"] == "name"


def test_in_window_article_still_beats_a_later_better_match():
    late_own = _article("Labcorp later story", "2026-11-09T08:00:00Z", instruments=["security:LH"])
    roundup = _article("Movers: Labcorp & more", T, instruments=["security:WEN", "security:LH"])
    out = catalysts.find_catalysts("LH", "Labcorp", BARS, FakeRouter([late_own, roundup]))
    assert out[0]["headline"] == "Movers: Labcorp & more" and out[0]["after_move"] is False


def test_first_word_of_name_counts_only_with_the_tag():
    """'Motorola beats' is about Motorola Solutions when tagged MSI; untagged it is too vague."""
    tagged = _article("Motorola beats", T, instruments=["security:MSI"])
    out = catalysts.find_catalysts("MSI", "Motorola Solutions Inc.", BARS, FakeRouter([tagged]))
    assert out[0]["status"] == "found" and out[0]["match"] == "company"
    vague = _article("Southern states brace for storms", T)
    out = catalysts.find_catalysts("SO", "Southern Copper Corp", BARS, FakeRouter([vague]))
    assert out[0]["status"] == "none"
