#!/usr/bin/env python3
"""
Put/Call Client - Fetch the CBOE equity put/call ratio from Cboe's daily statistics.

Cboe publishes one small JSON file per trading day with its put/call ratios.
No API key required. The file carries no date of its own, so the trading date
comes from the URL. A day that is not published (yet), a weekend or a holiday
answers with an HTTP error, so the client steps back one weekday at a time.

Data source:
  https://cdn.cboe.com/data/us/options/market_statistics/daily/YYYY-MM-DD_daily_options
"""

from datetime import date, datetime, timedelta
from typing import Optional
from zoneinfo import ZoneInfo

import requests

DAILY_URL_TEMPLATE = (
    "https://cdn.cboe.com/data/us/options/market_statistics/daily/{date}_daily_options"
)
EQUITY_RATIO_NAME = "EQUITY PUT/CALL RATIO"
SOURCE = "Cboe daily market statistics"

# Plausible range for the equity put/call ratio (matches the SKILL.md input guard)
MIN_VALID = 0.30
MAX_VALID = 1.50

TIMEOUT = 20
MAX_STALE_BUSINESS_DAYS = 3


def fetch_equity_put_call(
    *,
    as_of_date: Optional[date] = None,
    max_lookback_days: int = 5,
    url_template: str = DAILY_URL_TEMPLATE,
) -> Optional[dict]:
    """
    Fetch the latest CBOE equity put/call ratio on or before as_of_date.

    Tries as_of_date first, then earlier weekdays, up to max_lookback_days
    weekday requests in total.

    Returns:
        Dict with keys: value (float), date (str), is_fresh (bool),
        days_old (int), source (str). None when no valid reading was found.
    """
    today = as_of_date or datetime.now(ZoneInfo("America/New_York")).date()

    for day in _weekdays_back_from(today, max_lookback_days):
        value = _fetch_day(url_template.format(date=day.isoformat()))
        if value is None:
            continue
        days_old = _business_days_between(day, today)
        return {
            "value": value,
            "date": day.isoformat(),
            "is_fresh": days_old <= MAX_STALE_BUSINESS_DAYS,
            "days_old": days_old,
            "source": SOURCE,
        }
    return None


def _weekdays_back_from(start: date, count: int):
    """Yield up to ``count`` weekdays, starting at ``start`` and going back."""
    day = start
    yielded = 0
    while yielded < count:
        if day.weekday() < 5:
            yield day
            yielded += 1
        day -= timedelta(days=1)


def _fetch_day(url: str) -> Optional[float]:
    """Return the equity put/call ratio from one daily file, or None."""
    try:
        resp = requests.get(url, timeout=TIMEOUT)
        resp.raise_for_status()
        payload = resp.json()
    except (requests.RequestException, OSError, ValueError):
        return None

    ratios = payload.get("ratios") if isinstance(payload, dict) else None
    if not isinstance(ratios, list):
        return None

    for entry in ratios:
        if not isinstance(entry, dict):
            continue
        if str(entry.get("name", "")).strip().upper() != EQUITY_RATIO_NAME:
            continue
        try:
            value = float(entry.get("value"))
        except (TypeError, ValueError):
            return None
        if MIN_VALID <= value <= MAX_VALID:
            return round(value, 2)
        return None
    return None


def _business_days_between(data_date: date, today: date) -> int:
    from utils import count_business_days

    return max(count_business_days(data_date, today), 0)
