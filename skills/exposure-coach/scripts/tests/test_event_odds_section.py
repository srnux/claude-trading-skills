"""Tests for the optional, context-only "Event odds" section of the exposure-coach report."""

import json
import socket
import sys
import urllib.error
from datetime import datetime, timezone

import _event_odds
import _fx
import calculate_exposure as ce
import pytest

NOW = datetime(2026, 12, 4, 18, 0, tzinfo=timezone.utc)
RATE = _fx.FxRate(rate=1.1, as_of="2026-12-04T18:00:00Z", source="pinned")

POLY = {
    "events": [
        {
            "slug": "fed-decision-in-december",
            "title": "Fed Decision in December?",
            "markets": [
                {
                    "question": "Will the Fed increase interest rates by 25 bps?",
                    "description": "Resolves Yes on a 25 bps hike.",
                    "outcomes": '["Yes", "No"]',
                    "outcomePrices": '["0.9635", "0.0365"]',
                    "volumeNum": 21190287.38,
                    "liquidityNum": 500000.0,
                    "endDate": "2026-12-09T23:59:00Z",
                    "closed": False,
                    "active": True,
                },
                {
                    "question": "Will two people dissent?",
                    "outcomes": '["Yes", "No"]',
                    "outcomePrices": '["0.0845", "0.9155"]',
                    "volumeNum": 11391.6,
                    "endDate": "2026-12-09T15:59:00Z",
                    "closed": False,
                    "active": True,
                },
            ],
        }
    ]
}


def fake_fetch(url):
    if "gamma-api" in url:
        return json.dumps(POLY)
    return json.dumps({"events": [], "cursor": ""})


@pytest.fixture(autouse=True)
def _no_network(monkeypatch):
    def refuse(*args, **kwargs):
        raise AssertionError("tests must not open a network connection")

    monkeypatch.setattr(socket, "create_connection", refuse)
    monkeypatch.setattr(socket.socket, "connect", refuse)


def test_collect_labels_context_only_and_adds_eur_to_volumes():
    block = ce.collect_event_odds(NOW, RATE, fetch=fake_fetch)
    assert block["context_only"] is True
    assert block["label"] == "not an input to the exposure decision"
    odds = block["topics"]["fed_decision"]["odds"]
    big = next(o for o in odds if o["question"].startswith("Will the Fed increase"))
    assert big["volume_usd_eur"] == pytest.approx(21190287.38 / 1.1, abs=0.01)
    assert block["fx"]["eurusd"] == 1.1


def test_collect_survives_a_network_failure_with_a_note():
    def down(url):
        raise urllib.error.URLError("no route")

    block = ce.collect_event_odds(NOW, RATE, fetch=down)
    topic = block["topics"]["fed_decision"]
    assert topic["odds"] == []
    assert any("unavailable" in n for n in topic["notes"])


def test_collect_survives_an_unexpected_error_with_a_note():
    def broken(url):
        raise RuntimeError("boom")

    block = ce.collect_event_odds(NOW, RATE, fetch=broken)
    assert any("event odds" in n and "boom" in n for n in block["topics"]["fed_decision"]["notes"])


def test_markdown_section_is_labelled_and_shows_usd_with_eur():
    block = ce.collect_event_odds(NOW, RATE, fetch=fake_fetch)
    md = "\n".join(ce.format_event_odds_section(block, RATE))
    assert "## Event odds" in md
    assert "not an input to the exposure decision" in md
    assert "$21,190,287.38 (€19,263,897.62)" in md
    assert "illiquid" in md  # the 11k-volume dissent market is under the 100k fed_decision floor
    assert "Will the Fed increase interest rates by 25 bps?" in md


def test_markdown_section_without_a_rate_is_usd_only():
    block = ce.collect_event_odds(NOW, None, fetch=fake_fetch)
    md = "\n".join(ce.format_event_odds_section(block, None))
    assert "$21,190,287.38" in md and "€" not in md


def _run(monkeypatch, tmp_path, extra):
    out = tmp_path / ("with" if extra else "without")
    monkeypatch.setattr(sys, "argv", ["calculate_exposure.py", "--output-dir", str(out), *extra])
    assert ce.main() == 0
    files = sorted(out.glob("exposure_posture_*.json"))
    assert len(files) == 1
    return json.loads(files[0].read_text(encoding="utf-8")), files[0].with_suffix(".md")


def test_decision_is_identical_with_and_without_event_odds(monkeypatch, tmp_path):
    monkeypatch.setattr(_event_odds, "_http_get", fake_fetch)
    plain, plain_md = _run(monkeypatch, tmp_path, [])
    rich, rich_md = _run(monkeypatch, tmp_path, ["--event-odds", "--eurusd", "1.1"])
    assert "event_odds" not in plain
    assert "## Event odds" not in plain_md.read_text(encoding="utf-8")
    assert rich["event_odds"]["context_only"] is True
    assert "## Event odds" in rich_md.read_text(encoding="utf-8")
    for doc in (plain, rich):
        doc.pop("generated_at")
    rich.pop("event_odds")
    assert plain == rich


def test_event_odds_network_failure_leaves_the_run_successful(monkeypatch, tmp_path):
    def down(url):
        raise urllib.error.URLError("no route")

    monkeypatch.setattr(_event_odds, "_http_get", down)
    rich, rich_md = _run(monkeypatch, tmp_path, ["--event-odds", "--no-eur"])
    assert rich["exposure_ceiling_pct"] is not None
    assert "unavailable" in rich_md.read_text(encoding="utf-8")


def test_rate_is_resolved_once_and_json_and_markdown_share_it(monkeypatch, tmp_path):
    monkeypatch.setattr(_event_odds, "_http_get", fake_fetch)
    calls = []

    def one_shot(args, offline=False):
        calls.append(1)
        # a second resolution would get a different rate (or none, as on a failed fetch)
        return _fx.FxRate(rate=1.1 if len(calls) == 1 else 2.0, as_of="t", source="test")

    monkeypatch.setattr(_fx, "from_args", one_shot)
    rich, md_path = _run(monkeypatch, tmp_path, ["--event-odds"])
    assert len(calls) == 1
    assert rich["event_odds"]["fx"]["eurusd"] == 1.1
    md = md_path.read_text(encoding="utf-8")
    assert "$21,190,287.38 (€19,263,897.62)" in md
    assert "Euro values use EUR/USD 1.1000" in md
    assert "1 € = $" not in md


def test_markdown_section_hides_illiquid_markets_and_counts_them():
    block = ce.collect_event_odds(NOW, RATE, fetch=fake_fetch)
    md = "\n".join(ce.format_event_odds_section(block, RATE))
    fed = md.split("### Fed Decision")[1].split("### ")[0]
    assert "Will two people dissent?" not in fed  # 11k volume, under the 100k fed floor
    assert "1 illiquid market" in fed
    # the JSON keeps every market
    questions = [o["question"] for o in block["topics"]["fed_decision"]["odds"]]
    assert "Will two people dissent?" in questions
