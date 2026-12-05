"""Offline tests for scripts/event_odds/event_odds.py (Polymarket + Kalshi event odds).

Fixtures in scripts/tests/fixtures/event_odds/ are trimmed live answers recorded 2026-12-04.
Synthetic cases (closed, expired, malformed, one-sided, unparsable, missing prices) are built in
the tests by editing deep copies of those fixtures; they are marked "synthetic" below.
"""

from __future__ import annotations

import copy
import importlib.util
import json
import socket
import sys
import urllib.error
from datetime import date, datetime, timezone
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
SOURCE = REPO_ROOT / "scripts" / "event_odds" / "event_odds.py"
FIXTURES = REPO_ROOT / "scripts" / "tests" / "fixtures" / "event_odds"
NOW = datetime(2026, 12, 4, 18, 0, tzinfo=timezone.utc)


def _load():
    spec = importlib.util.spec_from_file_location("event_odds_under_test", SOURCE)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)
    return mod


eo = _load()


@pytest.fixture(autouse=True)
def _no_network(monkeypatch):
    def refuse(*args, **kwargs):
        raise AssertionError("event-odds tests must not open a network connection")

    monkeypatch.setattr(socket, "create_connection", refuse)
    monkeypatch.setattr(socket.socket, "connect", refuse)


def _poly():
    return json.loads((FIXTURES / "polymarket_public_search.json").read_text(encoding="utf-8"))


def _kalshi():
    return json.loads((FIXTURES / "kalshi_events.json").read_text(encoding="utf-8"))


CFG = {
    "verified": "2026-12-04",
    "kalshi_base_url": "https://api.elections.kalshi.com/trade-api/v2",
    "polymarket_search_url": "https://gamma-api.polymarket.com/public-search",
    "polymarket_events_status": "active",
    "topics": {
        "fed_decision": {
            "kalshi_series": ["KXFEDDECISION"],
            "polymarket_queries": ["fed decision december"],
            "min_volume_usd": 100000,
        },
        "tariffs": {
            "kalshi_series": ["KXNEWTARIFFS"],
            "polymarket_queries": ["tariffs"],
            "min_volume_usd": 5000,
        },
    },
}


def _router(poly=None, kalshi=None):
    """A fake fetch(url) -> text. A value that is an Exception is raised."""

    def fetch(url):
        body = poly if "gamma-api" in url else kalshi
        if isinstance(body, Exception):
            raise body
        return body if isinstance(body, str) else json.dumps(body)

    return fetch


def _by_question(odds):
    return {o["question"]: o for o in odds}


# --- topics config ---------------------------------------------------------------------------


def test_shipped_topics_cover_the_five_topics_and_the_verified_date():
    cfg = eo.load_topics()
    assert sorted(cfg["topics"]) == [
        "cpi",
        "fed_decision",
        "government_shutdown",
        "recession",
        "tariffs",
    ]
    assert cfg["verified"] == "2026-12-04"
    assert cfg["kalshi_base_url"] == "https://api.elections.kalshi.com/trade-api/v2"
    assert cfg["topics"]["fed_decision"]["kalshi_series"] == ["KXFEDDECISION", "KXFED"]
    assert cfg["topics"]["fed_decision"]["min_volume_usd"] == 100000


# --- Polymarket ------------------------------------------------------------------------------


def test_polymarket_drops_closed_and_expired():
    body = _poly()
    markets = body["events"][1]["markets"]  # synthetic edits on a copy of a real answer
    markets[0]["closed"] = True
    markets[1]["archived"] = True
    markets[2]["active"] = False
    markets[3]["endDate"] = "2026-12-01T00:00:00Z"
    result = eo.fetch_topic(
        "fed_decision", NOW, CFG, fetch=_router(poly=body, kalshi={"events": []})
    )
    questions = {o["question"] for o in result["odds"] if o["source"] == "polymarket"}
    assert len(questions) == 10 - 4
    assert markets[0]["question"] not in questions
    assert markets[3]["question"] not in questions
    assert result["dropped"] == 0  # closed/expired are not malformed


def test_polymarket_malformed_counted_not_empty():
    body = _poly()
    markets = body["events"][1]["markets"]
    markets[0]["outcomePrices"] = "not json"  # synthetic
    markets[1]["outcomePrices"] = '["0.5"]'  # synthetic: length mismatch
    markets[2]["outcomePrices"] = '["1.7", "-0.7"]'  # synthetic: out of range
    del markets[3]["endDate"]  # synthetic
    result = eo.fetch_topic(
        "fed_decision", NOW, CFG, fetch=_router(poly=body, kalshi={"events": []})
    )
    poly = [o for o in result["odds"] if o["source"] == "polymarket"]
    assert result["dropped"] == 4
    assert len(poly) == 6
    assert any("dropped" in n and "polymarket" in n for n in result["notes"])


def test_polymarket_unparsable_is_unavailable():
    for bad in ("<html>nope</html>", json.dumps({"events": "oops"}), json.dumps([1, 2])):
        result = eo.fetch_topic("fed_decision", NOW, CFG, fetch=_router(poly=bad, kalshi=_kalshi()))
        assert "polymarket" in result["unavailable"], bad
        assert not [o for o in result["odds"] if o["source"] == "polymarket"]
        assert any(n.startswith("polymarket") and "unavailable" in n for n in result["notes"])


def test_polymarket_fields_and_verbatim_question_and_rules():
    result = eo.fetch_topic(
        "fed_decision", NOW, CFG, fetch=_router(poly=_poly(), kalshi={"events": []})
    )
    raw = _poly()["events"][1]["markets"][3]
    got = _by_question(result["odds"])[raw["question"]]
    assert got["source"] == "polymarket"
    assert got["topic"] == "fed_decision"
    assert got["rules"] == raw["description"]
    assert got["outcomes"][0] == {"name": "Yes", "price": pytest.approx(0.9635)}
    assert got["volume_usd"] == pytest.approx(raw["volumeNum"])
    assert got["liquidity_usd"] == pytest.approx(raw["liquidityNum"])
    assert got["spread"] == pytest.approx(0.001)
    assert got["end_date"] == "2026-12-09T23:59:00Z"
    assert got["url"].startswith("https://polymarket.com/event/")
    assert got["fetched_at"] == "2026-12-04T18:00:00Z"
    assert got["illiquid"] is False


def test_polymarket_title_filter_keeps_only_matching_events():
    cfg = copy.deepcopy(CFG)
    cfg["topics"]["fed_decision"]["polymarket_title_filter"] = "^Fed Decision"
    result = eo.fetch_topic(
        "fed_decision", NOW, cfg, fetch=_router(poly=_poly(), kalshi={"events": []})
    )
    assert len([o for o in result["odds"] if o["source"] == "polymarket"]) == 5
    assert any("title_filter" in n for n in result["notes"])


def test_polymarket_request_uses_search_url_and_events_status_active():
    seen = []

    def fetch(url):
        seen.append(url)
        return json.dumps({"events": []})

    eo.fetch_topic("fed_decision", NOW, CFG, fetch=fetch)
    poly = [u for u in seen if "gamma-api" in u]
    assert len(poly) == 1
    assert "q=fed+decision+december" in poly[0] or "q=fed%20decision%20december" in poly[0]
    assert "events_status=active" in poly[0]
    assert "limit_per_type=" in poly[0]


# --- Kalshi ----------------------------------------------------------------------------------


def test_kalshi_mid_price_from_dollar_fields():
    result = eo.fetch_topic(
        "fed_decision", NOW, CFG, fetch=_router(poly={"events": []}, kalshi=_kalshi())
    )
    odds = [o for o in result["odds"] if o["source"] == "kalshi"]
    h25 = next(o for o in odds if "Hike" in o["question"] and "25" in o["question"])
    raw = next(m for m in _kalshi()["events"][0]["markets"] if m["ticker"].endswith("H25"))
    assert raw["yes_bid_dollars"] == "0.9600" and raw["yes_ask_dollars"] == "0.9700"
    assert h25["outcomes"][0]["name"] == "Yes"
    assert h25["outcomes"][0]["price"] == pytest.approx(0.965)
    assert h25["outcomes"][1] == {"name": "No", "price": pytest.approx(0.035)}
    assert h25["spread"] == pytest.approx(0.01)
    assert h25["rules"] == raw["rules_primary"]
    assert h25["question"] == raw["title"]
    assert h25["open_interest"] == pytest.approx(float(raw["open_interest_fp"]))
    assert h25["liquidity_usd"] is None
    assert h25["end_date"] == raw["expected_expiration_time"]
    assert h25["url"].startswith("https://kalshi.com/markets/kxfeddecision")


def test_kalshi_mid_price_from_cents_when_dollars_absent():
    body = _kalshi()
    market = body["events"][0]["markets"][3]  # synthetic: cents fields only
    for key in ("yes_bid_dollars", "yes_ask_dollars", "last_price_dollars"):
        del market[key]
    market.update({"yes_bid": 96, "yes_ask": 98, "last_price": 96})
    result = eo.fetch_topic(
        "fed_decision", NOW, CFG, fetch=_router(poly={"events": []}, kalshi=body)
    )
    got = _by_question(result["odds"])[market["title"]]
    assert got["outcomes"][0]["price"] == pytest.approx(0.97)
    assert got["spread"] == pytest.approx(0.02)


def test_kalshi_last_price_when_one_sided():
    body = _kalshi()
    market = body["events"][0]["markets"][0]
    # the recorded answer already has a one-sided book: bid 0.0000, ask 0.0100, last 0.0100
    assert market["yes_bid_dollars"] == "0.0000"
    market["last_price_dollars"] = "0.0300"  # synthetic: make last differ from the ask
    result = eo.fetch_topic(
        "fed_decision", NOW, CFG, fetch=_router(poly={"events": []}, kalshi=body)
    )
    got = _by_question(result["odds"])[market["title"]]
    assert got["outcomes"][0]["price"] == pytest.approx(0.03)
    assert got["spread"] is None


def test_kalshi_volume_is_contracts_times_mid_in_usd():
    result = eo.fetch_topic(
        "fed_decision", NOW, CFG, fetch=_router(poly={"events": []}, kalshi=_kalshi())
    )
    raw = next(m for m in _kalshi()["events"][0]["markets"] if m["ticker"].endswith("H25"))
    got = _by_question(result["odds"])[raw["title"]]
    assert got["volume_usd"] == pytest.approx(float(raw["volume_fp"]) * 0.965)


def test_kalshi_malformed_market_is_counted_and_unavailable_when_unparsable():
    body = _kalshi()
    markets = body["events"][0]["markets"]
    markets[0]["yes_bid_dollars"] = "abc"  # synthetic: unreadable price strings
    markets[0]["yes_ask_dollars"] = "abc"
    markets[0]["last_price_dollars"] = "abc"
    del markets[1]["title"]  # synthetic
    markets[2]["status"] = "closed"  # synthetic: not open, dropped silently
    result = eo.fetch_topic(
        "fed_decision", NOW, CFG, fetch=_router(poly={"events": []}, kalshi=body)
    )
    assert result["dropped"] == 2
    assert len([o for o in result["odds"] if o["source"] == "kalshi"]) == 2
    bad = eo.fetch_topic(
        "fed_decision", NOW, CFG, fetch=_router(poly={"events": []}, kalshi="not json")
    )
    assert "kalshi" in bad["unavailable"]


def test_kalshi_request_is_open_with_nested_markets_on_configured_base():
    seen = []

    def fetch(url):
        seen.append(url)
        return json.dumps({"events": [], "cursor": ""})

    eo.fetch_topic("fed_decision", NOW, CFG, fetch=fetch)
    kalshi = [u for u in seen if "kalshi" in u]
    assert len(kalshi) == 1
    assert kalshi[0].startswith("https://api.elections.kalshi.com/trade-api/v2/events?")
    assert "series_ticker=KXFEDDECISION" in kalshi[0]
    assert "status=open" in kalshi[0]
    assert "with_nested_markets=true" in kalshi[0]


# --- both sources ----------------------------------------------------------------------------


def test_illiquid_flag_uses_topic_threshold():
    result = eo.fetch_topic("fed_decision", NOW, CFG, fetch=_router(poly=_poly(), kalshi=_kalshi()))
    flags = {(o["source"], o["question"]): o["illiquid"] for o in result["odds"]}
    assert flags[("polymarket", "Will two people dissent the December Fed decision?")] is True
    assert (
        flags[
            (
                "polymarket",
                "Will the Fed increase interest rates by 25 bps after the December 2026 meeting?",
            )
        ]
        is False
    )
    cfg = copy.deepcopy(CFG)
    cfg["topics"]["fed_decision"]["min_volume_usd"] = 1_000
    again = eo.fetch_topic("fed_decision", NOW, cfg, fetch=_router(poly=_poly(), kalshi=_kalshi()))
    assert not any(o["illiquid"] for o in again["odds"] if o["source"] == "polymarket")


def test_question_and_rules_verbatim():
    result = eo.fetch_topic("fed_decision", NOW, CFG, fetch=_router(poly=_poly(), kalshi=_kalshi()))
    raw = _kalshi()["events"][0]["markets"][0]
    got = _by_question(result["odds"])[raw["title"]]
    assert got["question"] == raw["title"]
    assert got["rules"] == raw["rules_primary"]
    assert "\n" not in got["rules"] or got["rules"] == raw["rules_primary"]


def test_both_sources_returned_side_by_side():
    result = eo.fetch_topic("fed_decision", NOW, CFG, fetch=_router(poly=_poly(), kalshi=_kalshi()))
    assert {o["source"] for o in result["odds"]} == {"polymarket", "kalshi"}
    assert result["unavailable"] == []


def test_one_source_failing_only_adds_a_note_and_there_is_no_fallback():
    down = urllib.error.URLError("boom")
    result = eo.fetch_topic("fed_decision", NOW, CFG, fetch=_router(poly=down, kalshi=_kalshi()))
    assert {o["source"] for o in result["odds"]} == {"kalshi"}
    assert result["unavailable"] == ["polymarket"]
    assert any(n.startswith("polymarket") for n in result["notes"])
    result = eo.fetch_topic("fed_decision", NOW, CFG, fetch=_router(poly=_poly(), kalshi=down))
    assert {o["source"] for o in result["odds"]} == {"polymarket"}
    assert result["unavailable"] == ["kalshi"]


def test_unknown_topic_raises_a_clear_error():
    with pytest.raises(KeyError, match="no_such_topic"):
        eo.fetch_topic("no_such_topic", NOW, CFG, fetch=_router())


def test_events_in_window_filters_by_end_date():
    odds = eo.events_in_window(
        date(2026, 12, 9),
        date(2026, 12, 9),
        topics=["fed_decision"],
        now=NOW,
        cfg=CFG,
        fetch=_router(poly=_poly(), kalshi=_kalshi()),
    )
    assert odds
    assert all(o["end_date"].startswith("2026-12-09") for o in odds)
    assert not any(o["end_date"].startswith("2026-12-10") for o in odds)
    none = eo.events_in_window(
        date(2027, 6, 1),
        date(2027, 6, 30),
        topics=["fed_decision"],
        now=NOW,
        cfg=CFG,
        fetch=_router(poly=_poly(), kalshi=_kalshi()),
    )
    assert none == []


def test_events_in_window_carries_notes_and_unavailable_sources():
    boom = eo.SourceUnavailable("down")
    odds = eo.events_in_window(
        date(2026, 12, 9),
        date(2026, 12, 9),
        topics=["fed_decision"],
        now=NOW,
        cfg=CFG,
        fetch=_router(poly=boom, kalshi=boom),
    )
    assert odds == []
    assert set(odds.unavailable) == {"fed_decision:polymarket", "fed_decision:kalshi"}
    assert odds.notes and all(n.startswith("fed_decision: ") for n in odds.notes)
    ok = eo.events_in_window(
        date(2026, 12, 9),
        date(2026, 12, 9),
        topics=["fed_decision"],
        now=NOW,
        cfg=CFG,
        fetch=_router(poly=_poly(), kalshi=_kalshi()),
    )
    assert ok.unavailable == []


# --- formatting ------------------------------------------------------------------------------


def test_format_table_shows_illiquid_instead_of_price_and_usd_with_eur():
    result = eo.fetch_topic("fed_decision", NOW, CFG, fetch=_router(poly=_poly(), kalshi=_kalshi()))
    lines = eo.format_odds_table(result["odds"], usd=lambda v: f"${v:,.0f} (EUR {v / 1.1:,.0f})")
    text = "\n".join(lines)
    illiquid = [o for o in result["odds"] if o["illiquid"]]
    assert illiquid
    row = next(ln for ln in lines if illiquid[0]["question"] in ln)
    assert "illiquid" in row
    assert "(EUR " in row
    assert lines[0].startswith("| Topic |")
    assert "Yes 96.4%" in text or "Yes 96.3%" in text or "Yes 96.5%" in text


# --- HTTP layer (urlopen is faked; the socket guard stays on) --------------------------------


class _Resp:
    def __init__(self, text):
        self._text = text

    def read(self):
        return self._text.encode("utf-8")

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def _http_error(code, headers=None):
    import email.message

    msg = email.message.Message()
    for key, value in (headers or {}).items():
        msg[key] = value
    return urllib.error.HTTPError("https://x.test", code, "err", msg, None)


def test_http_get_retries_once_after_429_honouring_capped_retry_after(monkeypatch):
    calls, sleeps = [], []

    def fake_urlopen(req, timeout=None):
        calls.append((req.full_url, timeout, req.get_header("User-agent")))
        if len(calls) == 1:
            raise _http_error(429, {"Retry-After": "999"})
        return _Resp('{"ok": true}')

    monkeypatch.setattr(eo.urllib.request, "urlopen", fake_urlopen)
    assert eo._http_get("https://x.test/a", sleep=sleeps.append) == '{"ok": true}'
    assert len(calls) == 2
    assert calls[0][1] == 30
    assert calls[0][2] == "claude-trading-skills"
    assert sleeps == [60]


def test_http_get_second_429_raises(monkeypatch):
    def fake_urlopen(req, timeout=None):
        raise _http_error(429)

    monkeypatch.setattr(eo.urllib.request, "urlopen", fake_urlopen)
    with pytest.raises(eo.SourceUnavailable):
        eo._http_get("https://x.test/a", sleep=lambda s: None)


def test_http_get_retries_once_on_connection_reset(monkeypatch):
    calls = []

    def fake_urlopen(req, timeout=None):
        calls.append(1)
        if len(calls) == 1:
            raise urllib.error.URLError(ConnectionResetError(10054, "reset"))
        return _Resp("{}")

    monkeypatch.setattr(eo.urllib.request, "urlopen", fake_urlopen)
    assert eo._http_get("https://x.test/a", sleep=lambda s: None) == "{}"
    assert len(calls) == 2


def test_http_get_other_http_errors_are_not_retried(monkeypatch):
    calls = []

    def fake_urlopen(req, timeout=None):
        calls.append(1)
        raise _http_error(500)

    monkeypatch.setattr(eo.urllib.request, "urlopen", fake_urlopen)
    with pytest.raises(eo.SourceUnavailable):
        eo._http_get("https://x.test/a", sleep=lambda s: None)
    assert len(calls) == 1


def test_no_network_in_tests():
    with pytest.raises(AssertionError, match="must not open a network connection"):
        socket.create_connection(("example.com", 80))
    with pytest.raises(AssertionError):
        eo._http_get("https://gamma-api.polymarket.com/public-search?q=x", sleep=lambda s: None)


# --- sync and vendored copy --------------------------------------------------------------------


def _load_sync():
    path = REPO_ROOT / "scripts" / "sync_event_odds.py"
    spec = importlib.util.spec_from_file_location("sync_event_odds_under_test", path)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)
    return mod


def test_vendored_copy_embeds_topics_and_matches_the_yaml_source():
    sync = _load_sync()
    assert sync.main(["--check"]) == 0
    text = (REPO_ROOT / "skills" / "exposure-coach" / "scripts" / "_event_odds.py").read_text(
        encoding="utf-8"
    )
    assert text.startswith("# VENDORED from scripts/event_odds/event_odds.py")
    assert "# SYNC-TOPICS" in text and "_EMBEDDED_TOPICS_JSON = None" not in text
    spec = importlib.util.spec_from_file_location(
        "vendored_event_odds", REPO_ROOT / "skills/exposure-coach/scripts/_event_odds.py"
    )
    vendored = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(vendored)
    assert vendored.load_topics() == eo.load_topics()


def test_sync_check_reports_a_stale_copy(tmp_path, monkeypatch, capsys):
    sync = _load_sync()
    (tmp_path / "skills" / "exposure-coach" / "scripts").mkdir(parents=True)
    (tmp_path / "skills" / "exposure-coach" / "scripts" / "_event_odds.py").write_text("old\n")
    monkeypatch.setattr(sync, "REPO_ROOT", tmp_path)
    assert sync.main(["--check"]) == 1
    assert "_event_odds.py" in capsys.readouterr().out


# --- shortlist: keep the report readable -----------------------------------------------------


def _mk(topic, question, volume, illiquid=False):
    return {
        "source": "kalshi",
        "topic": topic,
        "question": question,
        "outcomes": [{"name": "Yes", "price": 0.5}],
        "end_date": "2026-12-16T19:00:00Z",
        "volume_usd": volume,
        "illiquid": illiquid,
        "url": None,
    }


def test_shortlist_drops_illiquid_and_keeps_the_most_traded_per_topic():
    odds = [
        _mk("fed", "f1", 10.0),
        _mk("fed", "f2", 50.0),
        _mk("fed", "f3", 30.0),
        _mk("fed", "f4", 40.0),
        _mk("fed", "thin", 1.0, illiquid=True),
        _mk("cpi", "c1", 5.0),
        _mk("cpi", "thin2", 1.0, illiquid=True),
    ]
    shown, hidden = eo.shortlist(odds, per_topic=3)
    assert [o["question"] for o in shown] == ["f2", "f4", "f3", "c1"]
    assert hidden == {"liquid": 1, "illiquid": 2}


def test_shortlist_of_only_illiquid_markets_shows_nothing():
    shown, hidden = eo.shortlist([_mk("cpi", "thin", 1.0, illiquid=True)])
    assert shown == [] and hidden == {"liquid": 0, "illiquid": 1}


def test_hidden_note_names_counts_and_points_to_the_json():
    assert eo.hidden_note({"liquid": 0, "illiquid": 0}) is None
    note = eo.hidden_note({"liquid": 2, "illiquid": 5})
    assert "2 less traded" in note and "5 illiquid" in note and "JSON" in note
    assert "1 illiquid market;" in eo.hidden_note({"liquid": 0, "illiquid": 1})


def test_odds_summary_is_short_for_a_real_sized_answer():
    """The 2026-12-02 replay listed 150 markets; the summary stays within a screen."""
    odds = [
        _mk(f"t{t}", f"q{t}-{i}", float(i), illiquid=i % 2 == 0)
        for t in range(5)
        for i in range(30)
    ]
    lines = eo.format_odds_summary(odds)
    rows = [ln for ln in lines if ln.startswith("| t")]
    assert len(rows) == 15
    assert "q0-29" in "\n".join(lines)  # the most traded market of each topic stays
    assert any("JSON" in ln for ln in lines)
