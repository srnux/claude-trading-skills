# VENDORED from scripts/event_odds/event_odds.py by scripts/sync_event_odds.py — do not edit.
# Edit the source (or config/event-odds/topics.yaml) and re-run: python3 scripts/sync_event_odds.py
# Portions Copyright 2026 Tauric Research, Apache-2.0; ported and modified for claude-trading-skills.
"""Event odds from Polymarket and Kalshi, as context for regime and hold-period questions.

Stdlib only, Python 3.9 syntax. Both sources are public and read-only: no keys, no trading
endpoints. They are shown side by side; one source failing only adds a note, never a fallback.
Event odds are context only and never feed a gate or a position size.

The Polymarket part is a port of TradingAgents src/data/polymarket/client.ts (Apache-2.0): the
same public-search call, the same per-market validation (malformed markets are counted in
``dropped``, never guessed at), the same drop of closed, archived, inactive and expired markets,
and the same rule that an unreadable answer means "source unavailable", never "no markets".

Topics (the exact Kalshi series and Polymarket queries per topic) live in
config/event-odds/topics.yaml. Vendored copies embed that file as JSON, because packaged skills
must not need PyYAML; the source copy reads the YAML directly.
"""

from __future__ import annotations

import json
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

BANNER = (
    "# VENDORED from scripts/event_odds/event_odds.py by scripts/sync_event_odds.py — do not edit.\n"
    "# Edit the source (or config/event-odds/topics.yaml) and re-run: "
    "python3 scripts/sync_event_odds.py\n"
)

# sync_event_odds.py replaces this exact line in vendored copies with the topics as JSON.
_EMBEDDED_TOPICS_JSON = r"""
{
  "kalshi_base_url": "https://api.elections.kalshi.com/trade-api/v2",
  "polymarket_events_status": "active",
  "polymarket_search_url": "https://gamma-api.polymarket.com/public-search",
  "topics": {
    "cpi": {
      "kalshi_series": [
        "KXCPI",
        "KXCPIYOY",
        "KXCPICORE",
        "KXCPICOREYOY"
      ],
      "min_volume_usd": 10000,
      "polymarket_queries": [
        "cpi inflation"
      ],
      "polymarket_title_filter": "\\b(US|U\\.S\\.)\\b"
    },
    "fed_decision": {
      "kalshi_series": [
        "KXFEDDECISION",
        "KXFED"
      ],
      "min_volume_usd": 100000,
      "polymarket_queries": [
        "fed decision december"
      ]
    },
    "government_shutdown": {
      "kalshi_series": [
        "KXGOVTSHUTDOWN",
        "KXGOVTSHUTLENGTH",
        "KXNUMSHUTDOWNS"
      ],
      "min_volume_usd": 10000,
      "polymarket_queries": [
        "government shutdown"
      ]
    },
    "recession": {
      "kalshi_series": [
        "KXRECSSNBER",
        "KXNBERRECESSQ",
        "KXTECHRECESS"
      ],
      "min_volume_usd": 20000,
      "polymarket_queries": [
        "recession"
      ],
      "polymarket_title_filter": "\\b(US|U\\.S\\.)\\b"
    },
    "tariffs": {
      "kalshi_series": [
        "KXTARIFFRATEPRC",
        "KXTARIFFREVENUE",
        "KXNEWTARIFFS"
      ],
      "min_volume_usd": 5000,
      "polymarket_queries": [
        "tariffs"
      ],
      "polymarket_title_filter": "\\b(US|U\\.S\\.|Trump|Sec\\.|Section)"
    }
  },
  "verified": "2026-12-04"
}
"""  # SYNC-TOPICS

TOPICS_PATH = Path(__file__).resolve().parents[2] / "config" / "event-odds" / "topics.yaml"
TIMEOUT_S = 30
RETRY_AFTER_MAX_S = 60
POLYMARKET_PAGE = 20
KALSHI_PAGE = 100
KALSHI_MAX_PAGES = 3
USER_AGENT = "claude-trading-skills"
KALSHI_OPEN = ("active", "open")


class SourceUnavailable(Exception):
    """A source could not be reached or answered in a form this client does not read."""


# --- topics ----------------------------------------------------------------------------------


def _load_yaml_topics(path):
    raise RuntimeError("topics.yaml is not shipped with a vendored copy")


def load_topics(path=None):
    """The topics config: the embedded JSON in a vendored copy, else the YAML file."""
    if path is None and _EMBEDDED_TOPICS_JSON is not None:
        return json.loads(_EMBEDDED_TOPICS_JSON)
    return _load_yaml_topics(path)


# --- HTTP ------------------------------------------------------------------------------------


def _retry_after(headers) -> float:
    try:
        value = float(headers.get("Retry-After", "") or 2)
    except (TypeError, ValueError, AttributeError):
        value = 2.0
    return max(0.0, min(value, float(RETRY_AFTER_MAX_S)))


def _is_reset(exc) -> bool:
    reason = getattr(exc, "reason", exc)
    return isinstance(reason, (ConnectionResetError, ConnectionAbortedError)) or (
        reason.__class__.__name__ == "RemoteDisconnected"
    )


def _http_get(url, timeout=TIMEOUT_S, sleep=time.sleep) -> str:
    """GET ``url`` and return the body text; one retry after a 429 or a connection reset."""
    retried = False
    while True:
        req = urllib.request.Request(
            url, headers={"User-Agent": USER_AGENT, "Accept": "application/json"}
        )
        try:
            with urllib.request.urlopen(req, timeout=timeout) as response:  # noqa: S310
                return response.read().decode("utf-8", "replace")
        except urllib.error.HTTPError as exc:
            if exc.code == 429 and not retried:
                retried = True
                sleep(_retry_after(exc.headers))
                continue
            raise SourceUnavailable(f"HTTP {exc.code}") from exc
        except (urllib.error.URLError, ConnectionError, TimeoutError, OSError) as exc:
            if _is_reset(exc) and not retried:
                retried = True
                sleep(1)
                continue
            raise SourceUnavailable(f"could not be reached ({exc.__class__.__name__})") from exc


def _get_json(fetch, url):
    try:
        text = fetch(url)
    except SourceUnavailable:
        raise
    except (urllib.error.URLError, OSError, ValueError) as exc:
        raise SourceUnavailable(f"could not be reached ({exc.__class__.__name__})") from exc
    try:
        return json.loads(text)
    except (TypeError, ValueError) as exc:
        raise SourceUnavailable("answered in a form this client does not read") from exc


# --- shared helpers --------------------------------------------------------------------------


def _iso(now) -> str:
    return now.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _parse_time(text):
    if not isinstance(text, str):
        raise ValueError("no timestamp")
    value = datetime.fromisoformat(text.strip().replace("Z", "+00:00"))
    return value if value.tzinfo else value.replace(tzinfo=timezone.utc)


def _number(value):
    """A finite float from a number or numeric string; ``None`` when it is neither."""
    if isinstance(value, bool) or value is None:
        return None
    try:
        out = float(value)
    except (TypeError, ValueError):
        return None
    return out if out == out and out not in (float("inf"), float("-inf")) else None


def _odds(
    source,
    topic,
    question,
    rules,
    outcomes,
    end_date,
    volume,
    liquidity,
    oi,
    spread,
    url,
    min_volume,
    now,
):
    return {
        "source": source,
        "topic": topic,
        "question": question,
        "rules": rules,
        "outcomes": outcomes,
        "end_date": end_date,
        "volume_usd": volume,
        "liquidity_usd": liquidity,
        "open_interest": oi,
        "spread": spread,
        "url": url,
        "illiquid": volume is None or volume < min_volume,
        "fetched_at": _iso(now),
    }


# --- Polymarket ------------------------------------------------------------------------------


def _json_string_list(value):
    """A JSON-encoded list of non-empty strings (how the search answers outcomes and prices)."""
    try:
        items = json.loads(value) if isinstance(value, str) else None
    except ValueError:
        return None
    if isinstance(items, list) and items and all(isinstance(i, str) and i.strip() for i in items):
        return items
    return None


def _polymarket_market(market, event, topic, min_volume, now):
    """``(Odds | None, malformed)``; ``None`` with malformed False means closed or expired."""
    question = market.get("question")
    outcomes = _json_string_list(market.get("outcomes"))
    prices = _json_string_list(market.get("outcomePrices"))
    closed = market.get("closed")
    try:
        end = _parse_time(market.get("endDate"))
    except ValueError:
        return None, True
    if not isinstance(question, str) or not question.strip() or outcomes is None or prices is None:
        return None, True
    if not isinstance(closed, bool) or len(outcomes) != len(prices):
        return None, True
    numbers = [_number(p) for p in prices]
    if any(n is None or n < 0 or n > 1 for n in numbers):
        return None, True
    if closed or market.get("archived") is True or market.get("active") is False or end <= now:
        return None, False
    slug = event.get("slug")
    volume = _number(market.get("volumeNum"))
    description = market.get("description")
    return (
        _odds(
            "polymarket",
            topic,
            question,
            description if isinstance(description, str) and description else None,
            [{"name": n, "price": p} for n, p in zip(outcomes, numbers)],
            market.get("endDate"),
            volume,
            _number(market.get("liquidityNum")),
            None,
            _number(market.get("spread")),
            f"https://polymarket.com/event/{slug}" if isinstance(slug, str) and slug else None,
            min_volume,
            now,
        ),
        False,
    )


def polymarket_search(query, topic, now, cfg, min_volume, title_filter=None, fetch=None):
    """``(odds, dropped, notes)`` for one public-search query. Raises SourceUnavailable."""
    fetch = fetch or _http_get
    params = {
        "q": query,
        "limit_per_type": str(POLYMARKET_PAGE),
        "events_status": cfg.get("polymarket_events_status", "active"),
    }
    url = f"{cfg['polymarket_search_url']}?{urllib.parse.urlencode(params)}"
    body = _get_json(fetch, url)
    events = body.get("events") if isinstance(body, dict) else None
    if not isinstance(events, list) and not (isinstance(body, dict) and events is None):
        raise SourceUnavailable("answered in a form this client does not read")
    pattern = re.compile(title_filter) if title_filter else None
    odds, dropped, skipped = [], 0, 0
    for event in events or []:
        if not isinstance(event, dict):
            raise SourceUnavailable("answered in a form this client does not read")
        markets = event.get("markets")
        if markets is not None and not isinstance(markets, list):
            raise SourceUnavailable("answered in a form this client does not read")
        if pattern is not None and not pattern.search(str(event.get("title", ""))):
            skipped += 1
            continue
        for market in markets or []:
            if not isinstance(market, dict):
                dropped += 1
                continue
            item, malformed = _polymarket_market(market, event, topic, min_volume, now)
            if malformed:
                dropped += 1
            elif item is not None:
                odds.append(item)
    notes = []
    if skipped:
        notes.append(
            f"polymarket: {skipped} event(s) for '{query}' skipped by title_filter {title_filter!r}"
        )
    pagination = body.get("pagination") if isinstance(body, dict) else None
    if isinstance(pagination, dict) and pagination.get("hasMore") is True:
        notes.append(f"polymarket: more results exist for '{query}' than the first page read")
    return odds, dropped, notes


# --- Kalshi ----------------------------------------------------------------------------------


def _kalshi_price(market, name):
    """A 0..1 price from ``<name>_dollars`` (string 0..1) or the cents field ``<name>`` / 100."""
    dollars = _number(market.get(f"{name}_dollars"))
    if dollars is not None:
        return dollars
    cents = _number(market.get(name))
    return None if cents is None else cents / 100.0


def _kalshi_market(market, event, topic, min_volume, now):
    """``(Odds | None, malformed)``; ``None`` with malformed False means not open."""
    title = market.get("title")
    if not isinstance(title, str) or not title.strip():
        return None, True
    status = market.get("status")
    if isinstance(status, str) and status not in KALSHI_OPEN:
        return None, False
    bid = _kalshi_price(market, "yes_bid")
    ask = _kalshi_price(market, "yes_ask")
    last = _kalshi_price(market, "last_price")
    spread = None
    if bid is not None and ask is not None and 0 < bid <= ask <= 1:
        price, spread = (bid + ask) / 2.0, ask - bid
    elif last is not None:
        price = last
    else:
        return None, True
    if not 0 <= price <= 1:
        return None, True
    contracts = _number(market.get("volume_fp"))
    end = market.get("expected_expiration_time") or market.get("close_time")
    series = event.get("series_ticker") or event.get("event_ticker")
    rules = market.get("rules_primary")
    return (
        _odds(
            "kalshi",
            topic,
            title,
            rules if isinstance(rules, str) and rules else None,
            [{"name": "Yes", "price": price}, {"name": "No", "price": 1.0 - price}],
            end if isinstance(end, str) else None,
            None if contracts is None else contracts * price,
            None,
            _number(market.get("open_interest_fp")),
            spread,
            f"https://kalshi.com/markets/{str(series).lower()}" if series else None,
            min_volume,
            now,
        ),
        False,
    )


def kalshi_series_events(series, topic, now, cfg, min_volume, fetch=None):
    """``(odds, dropped, notes)`` for one series. Raises SourceUnavailable."""
    fetch = fetch or _http_get
    odds, dropped, notes = [], 0, []
    cursor = ""
    for page in range(KALSHI_MAX_PAGES):
        params = {
            "series_ticker": series,
            "status": "open",
            "with_nested_markets": "true",
            "limit": str(KALSHI_PAGE),
        }
        if cursor:
            params["cursor"] = cursor
        url = f"{cfg['kalshi_base_url']}/events?{urllib.parse.urlencode(params)}"
        body = _get_json(fetch, url)
        events = body.get("events") if isinstance(body, dict) else None
        if not isinstance(events, list):
            raise SourceUnavailable("answered in a form this client does not read")
        for event in events:
            markets = event.get("markets") if isinstance(event, dict) else None
            if not isinstance(markets, list):
                dropped += 1
                continue
            for market in markets:
                if not isinstance(market, dict):
                    dropped += 1
                    continue
                item, malformed = _kalshi_market(market, event, topic, min_volume, now)
                if malformed:
                    dropped += 1
                elif item is not None:
                    odds.append(item)
        cursor = body.get("cursor") or ""
        if not cursor:
            break
    else:
        notes.append(
            f"kalshi: more events exist for {series} than the {KALSHI_MAX_PAGES} pages read"
        )
    return odds, dropped, notes


# --- public API ------------------------------------------------------------------------------


def fetch_topic(topic, now, cfg=None, fetch=None):
    """Odds for one topic from both sources, side by side.

    Returns ``{"odds": [...], "notes": [...], "dropped": int, "unavailable": [source, ...]}``.
    A source that fails adds a note and its name to ``unavailable``; the other is unaffected.
    """
    cfg = cfg if cfg is not None else load_topics()
    if topic not in cfg["topics"]:
        raise KeyError(f"unknown event-odds topic: {topic}")
    spec = cfg["topics"][topic]
    min_volume = float(spec.get("min_volume_usd", 0))
    odds, notes, unavailable = [], [], []
    dropped = 0

    seen = set()
    errors = []
    for query in spec.get("polymarket_queries", []):
        try:
            found, bad, extra = polymarket_search(
                query, topic, now, cfg, min_volume, spec.get("polymarket_title_filter"), fetch
            )
        except SourceUnavailable as exc:
            errors.append(f"polymarket: unavailable for '{query}' ({exc})")
            continue
        dropped += bad
        notes.extend(extra)
        for item in found:
            key = (item["url"], item["question"])
            if key not in seen:
                seen.add(key)
                odds.append(item)
    if errors:
        notes.extend(errors)
        if len(errors) == len(spec.get("polymarket_queries", [])):
            unavailable.append("polymarket")

    errors = []
    for series in spec.get("kalshi_series", []):
        try:
            found, bad, extra = kalshi_series_events(series, topic, now, cfg, min_volume, fetch)
        except SourceUnavailable as exc:
            errors.append(f"kalshi: unavailable for {series} ({exc})")
            continue
        dropped += bad
        notes.extend(extra)
        odds.extend(found)
    if errors:
        notes.extend(errors)
        if len(errors) == len(spec.get("kalshi_series", [])):
            unavailable.append("kalshi")

    if dropped:
        notes.append(f"{dropped} market(s) dropped as malformed (polymarket and kalshi combined)")
    return {"odds": odds, "notes": notes, "dropped": dropped, "unavailable": unavailable}


class WindowOdds(list):
    """The odds list from ``events_in_window``, plus the per-topic ``notes`` and ``unavailable``.

    A plain list for existing callers; ``unavailable`` holds "topic:source" for every source that
    could not be reached, so "no events" can be told apart from "could not look".
    """

    def __init__(self, items=()):
        super().__init__(items)
        self.notes = []
        self.unavailable = []


def events_in_window(start, end, topics=None, now=None, cfg=None, fetch=None):
    """Odds whose ``end_date`` falls on a day within ``[start, end]`` (UTC dates, inclusive)."""
    cfg = cfg if cfg is not None else load_topics()
    now = now or datetime.now(timezone.utc)
    out = WindowOdds()
    for topic in topics or sorted(cfg["topics"]):
        got = fetch_topic(topic, now, cfg, fetch)
        out.notes.extend(f"{topic}: {n}" for n in got["notes"])
        out.unavailable.extend(f"{topic}:{src}" for src in got["unavailable"])
        for item in got["odds"]:
            try:
                day = _parse_time(item["end_date"]).date()
            except ValueError:
                continue
            if start <= day <= end:
                out.append(item)
    return out


# --- formatting ------------------------------------------------------------------------------


def _percent(value) -> str:
    return f"{value * 100:.1f}%"


def format_odds_table(odds, usd=None):
    """Markdown table rows for ``odds``. ``usd`` formats a USD amount (e.g. with its EUR value).

    An illiquid market shows "illiquid" instead of its price.
    """
    usd = usd or (lambda v: f"${v:,.0f}")
    lines = [
        "| Topic | Source | Question | Odds | Volume | Ends | Link |",
        "|-------|--------|----------|------|--------|------|------|",
    ]
    for item in odds:
        if item["illiquid"]:
            shown = "illiquid"
        else:
            shown = ", ".join(f"{o['name']} {_percent(o['price'])}" for o in item["outcomes"])
        volume = "n/a" if item["volume_usd"] is None else usd(item["volume_usd"])
        ends = (item["end_date"] or "")[:10]
        question = item["question"].replace("|", "/")
        lines.append(
            f"| {item['topic']} | {item['source']} | {question} | {shown} | {volume} | "
            f"{ends} | {item['url'] or ''} |"
        )
    return lines


SHORTLIST_PER_TOPIC = 3


def shortlist(odds, per_topic=SHORTLIST_PER_TOPIC):
    """``(shown, hidden)`` for a readable report: illiquid markets are left out and each topic
    keeps its ``per_topic`` most traded markets (by USD volume), topics in first-seen order.
    ``hidden`` counts what was left out: ``{"liquid": n, "illiquid": m}``. Callers keep the
    full list in their JSON; this only shortens the Markdown."""
    hidden = {"liquid": 0, "illiquid": 0}
    by_topic = {}
    for item in odds:
        if item.get("illiquid"):
            hidden["illiquid"] += 1
            continue
        by_topic.setdefault(item.get("topic"), []).append(item)
    shown = []
    for items in by_topic.values():
        items = sorted(items, key=lambda o: -(o.get("volume_usd") or 0))
        shown.extend(items[:per_topic])
        hidden["liquid"] += max(0, len(items) - per_topic)
    return shown, hidden


def _count(n, word):
    return f"{n} {word} market{'' if n == 1 else 's'}"


def hidden_note(hidden):
    """One line saying what ``shortlist`` left out, or None when nothing was."""
    parts = []
    if hidden.get("liquid"):
        parts.append(_count(hidden["liquid"], "less traded"))
    if hidden.get("illiquid"):
        parts.append(_count(hidden["illiquid"], "illiquid"))
    if not parts:
        return None
    return f"Not shown: {' and '.join(parts)}; the JSON report lists every market."


def format_odds_summary(odds, usd=None, per_topic=SHORTLIST_PER_TOPIC):
    """``format_odds_table`` of the shortlist, followed by the hidden-markets line."""
    shown, hidden = shortlist(odds, per_topic)
    lines = format_odds_table(shown, usd=usd) if shown else []
    note = hidden_note(hidden)
    if note:
        lines.append("")
        lines.append(note)
    return lines
