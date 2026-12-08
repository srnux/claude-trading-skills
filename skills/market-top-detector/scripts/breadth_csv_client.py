#!/usr/bin/env python3
"""
Breadth CSV Client - Fetch 200DMA and 50DMA breadth from TraderMonty's public CSV.

Lightweight client for auto-fetching S&P 500 breadth data (% of stocks above
their 200-day and 50-day moving averages) from the market-breadth-analysis
GitHub Pages CSV. No API key required.

Data source:
  https://tradermonty.github.io/market-breadth-analysis/market_breadth_data.csv
"""

import csv
import io
import math
from datetime import date, datetime
from typing import Optional
from zoneinfo import ZoneInfo

import requests

DEFAULT_DETAIL_URL = "https://tradermonty.github.io/market-breadth-analysis/market_breadth_data.csv"

TIMEOUT = 30


def fetch_breadth_snapshot(
    url: str = DEFAULT_DETAIL_URL,
    *,
    as_of_date: Optional[date] = None,
) -> dict:
    """
    Fetch the latest 200DMA and 50DMA breadth values with one CSV download.

    Returns:
        {"200dma": reading | None, "50dma": reading | None}, where a reading is
        a dict with keys: value (0-100%), date (str), is_fresh (bool),
        days_old (int), source (str). Each level uses the latest row on or
        before as_of_date that carries a value for that level.
    """
    rows = _fetch_detail_csv(url)
    if as_of_date is not None:
        rows = [row for row in rows if _row_on_or_before(row, as_of_date)]
    return {
        "200dma": _latest_reading(rows, "Breadth_Index_Raw", as_of_date),
        "50dma": _latest_reading(rows, "Breadth_50_Index_Raw", as_of_date),
    }


def fetch_breadth_200dma(
    url: str = DEFAULT_DETAIL_URL,
    *,
    as_of_date: Optional[date] = None,
) -> Optional[dict]:
    """
    Fetch the latest 200DMA breadth value from TraderMonty CSV.

    Returns:
        Dict with keys: value (0-100%), date (str), is_fresh (bool),
        days_old (int), source (str).
        None if fetch fails or CSV is empty.
    """
    return fetch_breadth_snapshot(url, as_of_date=as_of_date)["200dma"]


def _latest_reading(rows: list, key: str, as_of_date: Optional[date]) -> Optional[dict]:
    """Build a reading from the latest row that has a value for ``key``."""
    for row in reversed(rows):
        raw_value = row.get(key)
        if raw_value is None:
            continue
        date_str = row["Date"]
        freshness = _check_data_freshness(date_str, as_of_date=as_of_date)
        return {
            "value": round(raw_value * 100, 2),
            "date": date_str,
            "is_fresh": freshness["is_fresh"],
            "days_old": freshness["days_old"],
            "source": "TraderMonty CSV",
        }
    return None


def _fetch_detail_csv(url: str) -> list:
    """Fetch and parse the detail CSV. Returns rows sorted by date ascending."""
    try:
        resp = requests.get(url, timeout=TIMEOUT)
        resp.raise_for_status()
    except (requests.RequestException, OSError, ValueError):
        return []

    reader = csv.DictReader(io.StringIO(resp.text))
    rows = []

    for raw_row in reader:
        try:
            row = _parse_detail_row(raw_row)
            rows.append(row)
        except (ValueError, KeyError):
            continue

    if not rows:
        return []

    rows.sort(key=lambda r: r["Date"])
    return rows


def _row_on_or_before(row: dict, as_of_date: date) -> bool:
    try:
        row_date = date.fromisoformat(row["Date"])
    except (KeyError, TypeError, ValueError):
        return False
    return row_date <= as_of_date


def _check_data_freshness(
    date_str: str,
    max_stale_days: int = 5,
    *,
    as_of_date: Optional[date] = None,
) -> dict:
    """Check if data date is within acceptable freshness window.

    Uses business days so Friday data remains fresh on Monday.
    Future dates return is_fresh=False, days_old=None.
    """
    from utils import count_business_days

    try:
        data_date = datetime.strptime(date_str, "%Y-%m-%d").date()
    except ValueError:
        return {"is_fresh": False, "days_old": None}

    today = as_of_date or datetime.now(ZoneInfo("America/New_York")).date()

    # Reject future dates
    if data_date > today:
        return {"is_fresh": False, "days_old": None}

    biz_days = count_business_days(data_date, today)
    return {
        "is_fresh": biz_days <= max_stale_days,
        "days_old": biz_days,
    }


def _parse_detail_row(raw: dict) -> dict:
    """Convert a raw CSV row dict to properly typed values."""
    return {
        "Date": raw["Date"].strip(),
        "S&P500_Price": float(raw["S&P500_Price"]),
        "Breadth_Index_Raw": float(raw["Breadth_Index_Raw"]),
        "Breadth_Index_200MA": float(raw["Breadth_Index_200MA"]),
        "Breadth_Index_8MA": float(raw["Breadth_Index_8MA"]),
        "Breadth_200MA_Trend": int(raw["Breadth_200MA_Trend"]),
        "Bearish_Signal": _parse_bool(raw["Bearish_Signal"]),
        "Is_Peak": _parse_bool(raw["Is_Peak"]),
        "Is_Trough": _parse_bool(raw["Is_Trough"]),
        "Is_Trough_8MA_Below_04": _parse_bool(raw["Is_Trough_8MA_Below_04"]),
        # 50DMA breadth is optional: older rows and older CSV layouts lack it
        "Breadth_50_Index_Raw": _parse_optional_float(raw.get("Breadth_50_Index_Raw")),
    }


def _parse_optional_float(val: Optional[str]) -> Optional[float]:
    """Parse a float, returning None for a missing, blank or NaN cell."""
    if val is None:
        return None
    text = val.strip()
    if not text:
        return None
    try:
        number = float(text)
    except ValueError:
        return None
    if math.isnan(number):
        return None
    return number


def _parse_bool(val: str) -> bool:
    """Parse boolean from CSV string."""
    return val.strip().lower() in ("true", "1", "yes")
