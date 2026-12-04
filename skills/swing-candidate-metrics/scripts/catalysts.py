"""Catalyst check for swing candidates (placeholder; the search itself lands in Task 8).

``find_catalysts`` will look for the news behind each large daily move of the last
``lookback`` sessions, searching by company name (never by ticker symbol alone). Until
that lands it returns an empty list, so the ``catalysts`` field of every ticker in the
swing-metrics report is ``[]``.
"""

from __future__ import annotations


def find_catalysts(ticker, company_name, bars, router, lookback=60, min_move_pct=2.0):
    """Return the catalysts behind recent large moves of ``ticker``.

    Args:
        ticker: the symbol, used only to label results.
        company_name: the name news is searched by (may be None).
        bars: ascending daily rows (``date``, ``close`` ...) from the levels chain.
        router: the data layer that can search news (unused until Task 8).
        lookback: sessions to scan.
        min_move_pct: smallest absolute daily move, in percent, that needs a reason.

    Returns:
        A list of catalyst dicts. Empty until Task 8 fills it in.
    """
    return []
