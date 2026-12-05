"""Catalyst check for swing candidates: the news behind each large daily move.

News is searched by company name, never by ticker alone. A search for ``LH`` returns
Lufthansa articles even as ``XNYS:LH``, while "Labcorp" returns the relevant ones, so a
"no catalyst found" from a ticker search is not reliable. The query is the company name with
trailing legal suffixes (Inc., Corp., Holdings, plc, N.V., AG, SE ...) stripped to improve
recall. Only when no name can be found is the ticker used, and every result is then marked
``unreliable``.

The ``router`` is anything with ``fetch(capability, *args, **kw) -> RoutedResult`` that serves
the ``news`` capability (``query, since=, until=, limit=``) and, when the name is unknown, the
``profile`` capability (``symbol`` -> company name). With no news source configured a move gets
status ``none`` and a note that news was not searched; a source that failed or refused the
request gets a note naming the failure instead. Neither is "no catalyst". Search windows are
sent as ISO 8601 instants (``2026-11-04T00:00:00Z``); Tauric refuses a bare date.
"""

from __future__ import annotations

import re
from datetime import date, timedelta

NEWS_LIMIT = 10
MAX_SEARCHES = 12
_LEGAL_SUFFIXES = frozenset(
    {
        "inc",
        "incorporated",
        "corp",
        "corporation",
        "holdings",
        "holding",
        "co",
        "company",
        "ltd",
        "limited",
        "plc",
        "nv",
        "ag",
        "se",
        "sa",
        "llc",
        "lp",
    }
)
_NOT_SEARCHED_NOTE = "news was not searched (no news source available), so nothing can be said"


def clean_company_name(name: str) -> str:
    """Strip trailing legal suffixes ("Labcorp Holdings Inc." -> "Labcorp"); keep one word."""
    words = str(name or "").replace(",", " ").split()
    while len(words) > 1 and re.sub(r"[.\s]", "", words[-1]).lower() in _LEGAL_SUFFIXES:
        words.pop()
    return " ".join(words)


def _name_of(value):
    """A company name from a plain string or a Tauric/FMP-shaped profile dict."""
    if isinstance(value, str):
        return value.strip() or None
    if isinstance(value, dict):
        inst = value.get("instrument")
        for cand in (
            inst.get("name") if isinstance(inst, dict) else None,
            value.get("name"),
            value.get("company_name"),
            value.get("companyName"),
        ):
            if isinstance(cand, str) and cand.strip():
                return cand.strip()
    return None


def resolve_company_name(ticker, company_name, router) -> tuple:
    """(name, source, note): given name, then the profile route (Tauric, FMP), then ticker."""
    if company_name:
        return company_name, "given", None
    if router is not None:
        try:
            routed = router.fetch("profile", ticker)
        except Exception:  # noqa: BLE001 - a broken profile source only leaves the name unknown
            routed = None
        name = _name_of(getattr(routed, "data", None))
        if name:
            return name, routed.source or "profile", None
    return (
        ticker,
        "ticker",
        f"company name unknown, searched by ticker {ticker}; results are unreliable "
        "(a ticker can match another company)",
    )


def _moves(bars, lookback: int, min_move_pct: float) -> list:
    rows = list(bars or [])
    out = []
    for i in range(max(1, len(rows) - lookback), len(rows)):
        prev, cur = rows[i - 1].get("close"), rows[i].get("close")
        if not prev or cur is None or prev <= 0:
            continue
        pct = (cur / prev - 1) * 100
        if abs(pct) >= min_move_pct:
            out.append((str(rows[i].get("date"))[:10], round(pct, 2)))
    return out


def _next_session(session: date) -> date:
    """The next weekday after ``session`` (holidays are not modelled)."""
    nxt = session + timedelta(days=1)
    while nxt.weekday() >= 5:
        nxt += timedelta(days=1)
    return nxt


def _stop_reason(notes):
    for note in notes:
        for kind in ("not_configured", "rate_limited", "quota"):
            if note.endswith(": " + kind):
                return kind
    return None


def _not_searched_note(notes) -> str:
    """Why a move was not searched: no source at all, or a source that failed or refused."""
    failures = [n for n in notes if not n.endswith(": not_configured")]
    if failures:
        return f"news search failed ({'; '.join(failures)}), so nothing can be said"
    return _NOT_SEARCHED_NOTE


def _day(value):
    try:
        return date.fromisoformat(str(value)[:10])
    except ValueError:
        return None


def _article(item) -> dict:
    inner = item.get("article") if isinstance(item, dict) else None
    return inner if isinstance(inner, dict) else (item if isinstance(item, dict) else {})


def _search(router, query: str, since: str, until: str) -> tuple:
    """(articles, searched, source, notes) for one window; never raises."""
    try:
        routed = router.fetch("news", query, since=since, until=until, limit=NEWS_LIMIT)
    except Exception as exc:  # noqa: BLE001 - search trouble is a note, never a crash
        return [], False, None, [f"search failed ({type(exc).__name__})"]
    notes = list(getattr(routed, "notes", []) or [])
    source = getattr(routed, "source", None)
    articles = list(getattr(routed, "data", None) or [])
    searched = source is not None or any(n.endswith((": empty", ": no_data")) for n in notes)
    return articles, searched, source, notes


def find_catalysts(ticker, company_name, bars, router, lookback=60, min_move_pct=2.0):
    """Return one entry per large daily move of ``ticker`` in the last ``lookback`` sessions.

    Args:
        ticker: the symbol, used to label results (and as the last-resort query).
        company_name: the name news is searched by (resolved through ``router`` if None).
        bars: ascending daily rows (``date``, ``close``) from the levels chain.
        router: serves the ``news`` and ``profile`` capabilities; None disables the check.
        lookback: sessions to scan.
        min_move_pct: smallest absolute close-to-close move, in percent, that needs a reason.

    Returns:
        ``[{"date", "move_pct", "status": "found"|"none", "headline", "publisher",
        "published_at", "after_move", "unreliable", "note", "searches": [...]}]``. The window
        is the move's session through the next trading session (weekdays; a Friday move
        searches through Monday); an article published after that date is flagged
        ``after_move``. At most 12 moves are searched per ticker (the largest by absolute
        move, most recent first on ties); the rest are listed as not searched. Searching
        stops after the first answer whose route notes show not_configured, rate_limited or
        quota, and the remaining moves are listed as not searched.
    """
    moves = _moves(bars, lookback, min_move_pct)
    if not moves or router is None:
        return []
    name, name_source, name_note = resolve_company_name(ticker, company_name, router)
    query = name if name_source == "ticker" else clean_company_name(name)
    one_word_note = None
    if name_source != "ticker" and len(query.split()) == 1:
        one_word_note = (
            f"query is the single word '{query}'; matches may be unrelated to the company"
        )
    ranked = sorted(range(len(moves)), key=lambda i: (-abs(moves[i][1]), -i))
    allowed = set(ranked[:MAX_SEARCHES])
    stop = None  # route-note kind that ended the searching
    results = []
    for idx, (day, pct) in enumerate(moves):
        session = _day(day)
        if session is None:
            continue
        end = _next_session(session)
        # Tauric refuses a bare date: the window is whole UTC days as ISO instants.
        since, until = f"{day}T00:00:00Z", f"{end.isoformat()}T23:59:59Z"
        skip = None
        if idx not in allowed:
            skip = f"not searched (cap of {MAX_SEARCHES} per ticker)"
        elif stop:
            skip = f"not searched ({stop} on an earlier search)"
        if skip:
            articles, searched, source, notes = [], False, None, [skip]
        else:
            articles, searched, source, notes = _search(router, query, since, until)
            stop = _stop_reason(notes)
        search = {
            "query": query,
            "since": since,
            "until": until,
            "searched": searched,
            "source": source,
            "results": len(articles),
            "notes": notes,
        }
        entry = {
            "date": day,
            "move_pct": pct,
            "status": "none",
            "headline": None,
            "publisher": None,
            "published_at": None,
            "after_move": False,
            "unreliable": name_source == "ticker",
            "note": None,
            "searches": [search],
        }
        pick = None
        for item in articles:
            published = _day(_article(item).get("published_at"))
            late = published is not None and published > end
            if pick is None or (pick[1] and not late):
                pick = (item, late)
        if pick is not None:
            info = _article(pick[0])
            entry.update(
                status="found",
                headline=info.get("title"),
                publisher=info.get("publisher"),
                published_at=info.get("published_at"),
                after_move=pick[1],
            )
            if pick[1]:
                entry["note"] = "only articles published after the move were found"
        elif skip:
            entry["note"] = skip
        elif not searched:
            entry["note"] = _not_searched_note(notes)
        if one_word_note:
            entry["note"] = f"{entry['note']}; {one_word_note}" if entry["note"] else one_word_note
        if name_note:
            entry["note"] = f"{entry['note']}; {name_note}" if entry["note"] else name_note
        results.append(entry)
    return results
