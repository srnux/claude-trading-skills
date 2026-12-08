#!/usr/bin/env python3
"""
SEC 13F Flows - market-wide big-investor buying/selling from the SEC Form 13F data sets.

Reads the two newest quarterly ZIPs the user downloaded by hand from
https://www.sec.gov/data-research/sec-markets-data/form-13f-data-sets into
``data/sec-13f/`` and compares what the same investment managers held in
S&P 500 stocks at the two quarter ends.

Method:
  1. Filings: per manager (CIK) and quarter, the latest complete 13F-HR holdings
     report; a RESTATEMENT amendment replaces the original. A filing whose rows
     in the data set fall short of the entry count it declares is incomplete and
     not used. Only managers with a usable filing for both quarters count, so new,
     late or incomplete filers do not look like buying or selling.
  2. Rows: shares (SH) only; options (PUT/CALL) and bond principal (PRN) dropped.
  3. Securities: the largest CUSIPs by value are mapped to tickers via OpenFIGI
     (free, no key; cached in state/sec-13f/cusip_map.json) and kept when the
     ticker is an S&P 500 member (GICS sector from the public constituents CSV).
  4. Bad rows: a manager's holding whose value / shares is far from the stock's
     median price (typing errors, e.g. dollars in the share column) is dropped
     for that stock in both quarters.
  5. Splits: when most managers' share counts changed by a factor k and the
     median price by about 1/k (k >= 1.5 or <= 1/1.5), the later share counts
     are divided by k. All CUSIPs of one ticker (e.g. old and new after a
     corporate action) are combined.
  6. Flow: change in shares x latest median price, as % of the earlier holding
     valued at that price. Summed per sector and for the whole S&P 500 sample.
     A stock above +/-50% is treated as a data problem: listed, not counted.

Output (exposure-coach input ``--institutional``):
  reports/institutional_13f_flows_<YYYY>Q<n>.json  (+ .md)
  with ``flow_direction``, ``net_flow_pct`` and ``sector_flows`` (% per sector).

Usage:
  python3 sec_13f_flows.py                       # reuse the report if it exists
  python3 sec_13f_flows.py --force               # rebuild
  python3 sec_13f_flows.py --data-dir data/sec-13f --output-dir reports/
"""

from __future__ import annotations

import argparse
import csv
import io
import json
import re
import statistics
import sys
import time
import zipfile
from collections import Counter
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import date, datetime
from pathlib import Path
from typing import Callable

import requests

ZIP_NAME_RE = re.compile(r"^(\d{2}[a-z]{3}\d{4})-(\d{2}[a-z]{3}\d{4})_form13f\.zip$", re.I)

OPENFIGI_URL = "https://api.openfigi.com/v3/mapping"
OPENFIGI_JOBS_PER_REQUEST = 10  # limit without an API key
OPENFIGI_PAUSE_SECONDS = 2.6  # 25 requests per minute without a key

CONSTITUENTS_URL = (
    "https://raw.githubusercontent.com/datasets/s-and-p-500-companies/main/data/constituents.csv"
)

# GICS sector names -> names exposure-coach's bias logic reads
SECTOR_NAME = {"Information Technology": "Technology"}

# A filing counts as complete when the data set holds at least this share of
# the entries its summary page declares.
MIN_COMPLETENESS = 0.95
# A holding's own price (value / shares) must lie within this band of the median
PRICE_BAND = (0.5, 2.0)
# Split: managers' median share ratio and the inverse price ratio agree within
# SPLIT_TOLERANCE and are at least SPLIT_MIN_RATIO apart from 1 (either way)
SPLIT_MIN_RATIO = 1.5
SPLIT_TOLERANCE = 0.2
# A single stock whose net flow exceeds this (in %) is a data problem, not a
# flow (e.g. an undetected corporate action); it is listed but not counted
OUTLIER_FLOW_PCT = 50.0

# Net flow thresholds (% of the earlier holding's value, same managers).
# Calibrated on three quarter pairs (2025Q3->Q4 +0.02%, ->2026Q1 +0.32%,
# ->2026Q2 +1.62%): normal quarters sit near 0, so +/-0.5% is the first level
# that stands out from quarter-to-quarter noise.
STRONG_FLOW_PCT = 1.5
FLOW_PCT = 0.5

csv.field_size_limit(10_000_000)


# ---------------------------------------------------------------------------
# ZIP discovery
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class DataSet:
    path: Path
    window_start: date
    window_end: date


def _parse_window_date(text: str) -> date:
    return datetime.strptime(text, "%d%b%Y").date()


def find_data_sets(data_dir: Path) -> list[DataSet]:
    """Return the SEC 13F ZIPs in data_dir, oldest window first."""
    sets = []
    for path in Path(data_dir).glob("*.zip"):
        match = ZIP_NAME_RE.match(path.name)
        if not match:
            continue
        sets.append(
            DataSet(
                path=path,
                window_start=_parse_window_date(match.group(1)),
                window_end=_parse_window_date(match.group(2)),
            )
        )
    return sorted(sets, key=lambda s: s.window_end)


def pick_pair(data_sets: list[DataSet], until: date | None = None) -> list[DataSet]:
    """The two newest data sets whose window ends on or before ``until``
    (all of them when None); empty when fewer than two qualify."""
    eligible = [d for d in data_sets if until is None or d.window_end <= until]
    return eligible[-2:] if len(eligible) >= 2 else []


# ---------------------------------------------------------------------------
# Filings
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class Filing:
    accession: str
    cik: str
    period: date
    filed: date
    declared_entries: int | None = None
    restatement: bool = False


def _read_tsv(zf: zipfile.ZipFile, name: str) -> Iterable[dict]:
    with zf.open(name) as raw:
        text = io.TextIOWrapper(raw, encoding="utf-8", errors="replace", newline="")
        yield from csv.DictReader(text, delimiter="\t")


def _sec_date(text: str) -> date | None:
    try:
        return datetime.strptime(text.strip(), "%d-%b-%Y").date()
    except (ValueError, AttributeError):
        return None


def _int_or_none(text: str | None) -> int | None:
    try:
        return int(float(text))
    except (TypeError, ValueError):
        return None


def read_filings(zip_path: Path) -> list[Filing]:
    """13F-HR holdings reports in one ZIP: originals and RESTATEMENT amendments.

    NEW HOLDINGS amendments (add-ons to an earlier report) and 13F-NT notices
    are not holdings reports of their own and are dropped.
    """
    with zipfile.ZipFile(zip_path) as zf:
        amendment = {}
        for row in _read_tsv(zf, "COVERPAGE.tsv"):
            if (row.get("ISAMENDMENT") or "").strip().upper() in ("Y", "TRUE", "1"):
                amendment[row["ACCESSION_NUMBER"]] = (row.get("AMENDMENTTYPE") or "").strip()
        declared = {
            row["ACCESSION_NUMBER"]: _int_or_none(row.get("TABLEENTRYTOTAL"))
            for row in _read_tsv(zf, "SUMMARYPAGE.tsv")
        }
        filings = []
        for row in _read_tsv(zf, "SUBMISSION.tsv"):
            kind = (row.get("SUBMISSIONTYPE") or "").strip().upper()
            accession = row["ACCESSION_NUMBER"]
            if kind == "13F-HR":
                restatement = False
            elif kind == "13F-HR/A" and amendment.get(accession, "").upper() == "RESTATEMENT":
                restatement = True
            else:
                continue
            if kind == "13F-HR" and accession in amendment:
                continue
            period = _sec_date(row.get("PERIODOFREPORT", ""))
            filed = _sec_date(row.get("FILING_DATE", ""))
            if period is None or filed is None:
                continue
            filings.append(
                Filing(
                    accession,
                    row["CIK"].strip(),
                    period,
                    filed,
                    declared.get(accession),
                    restatement,
                )
            )
    return filings


def main_period(filings: list[Filing]) -> date:
    """The quarter end most original filings in a ZIP report on."""
    counts = Counter(f.period for f in filings if not f.restatement)
    if not counts:
        raise ValueError("no 13F-HR filings found")
    return counts.most_common(1)[0][0]


def is_complete(filing: Filing, rows_in_data: int) -> bool:
    """True when the data set holds (almost) every entry the filing declares."""
    if not filing.declared_entries:
        return rows_in_data > 0
    return rows_in_data >= MIN_COMPLETENESS * filing.declared_entries


def select_filings(
    filings: Iterable[Filing],
    periods: tuple[date, date],
    row_counts: dict[str, int] | None = None,
) -> dict[str, date]:
    """Accession -> period for each manager's latest complete filing per period,
    limited to managers that have one for both periods.

    Without row_counts every filing counts as complete.
    """
    latest: dict[tuple[str, date], Filing] = {}
    for filing in filings:
        if filing.period not in periods:
            continue
        if row_counts is not None and not is_complete(filing, row_counts.get(filing.accession, 0)):
            continue
        key = (filing.cik, filing.period)
        best = latest.get(key)
        if best is None or (filing.filed, filing.restatement, filing.accession) > (
            best.filed,
            best.restatement,
            best.accession,
        ):
            latest[key] = filing

    by_period = {p: {cik for (cik, per) in latest if per == p} for p in periods}
    common = by_period[periods[0]] & by_period[periods[1]]
    return {f.accession: f.period for (cik, _p), f in latest.items() if cik in common}


# ---------------------------------------------------------------------------
# Holdings
# ---------------------------------------------------------------------------


def _share_row(row: dict) -> tuple[str, float, float] | None:
    """(CUSIP, shares, value) of a plain share holding row, else None."""
    if (row.get("SSHPRNAMTTYPE") or "").strip().upper() != "SH":
        return None
    if (row.get("PUTCALL") or "").strip():
        return None
    cusip = (row.get("CUSIP") or "").strip().upper()
    if len(cusip) != 9:
        return None
    try:
        return cusip, float(row["SSHPRNAMT"]), float(row["VALUE"])
    except (TypeError, ValueError, KeyError):
        return None


def scan_holdings(
    zip_paths: Iterable[Path], accession_period: dict[str, date]
) -> tuple[dict[str, int], Counter]:
    """First pass: rows per accession (all of them) and value per CUSIP over both
    periods (to pick which securities to map; old CUSIPs of a renamed security
    only appear in the earlier period)."""
    rows: dict[str, int] = Counter()
    value_by_cusip: Counter = Counter()
    for zip_path in zip_paths:
        with zipfile.ZipFile(zip_path) as zf:
            for row in _read_tsv(zf, "INFOTABLE.tsv"):
                accession = row["ACCESSION_NUMBER"]
                rows[accession] += 1
                if accession not in accession_period:
                    continue
                parsed = _share_row(row)
                if parsed:
                    value_by_cusip[parsed[0]] += parsed[2]
    return dict(rows), value_by_cusip


def collect_positions(
    zip_paths: Iterable[Path],
    accession_period: dict[str, date],
    accession_cik: dict[str, str],
    cusips: set[str],
) -> dict[tuple[date, str], dict[str, list[float]]]:
    """Second pass: (period, CUSIP) -> {manager CIK: [shares, value]} for the
    selected filings and the wanted CUSIPs."""
    positions: dict[tuple[date, str], dict[str, list[float]]] = {}
    for zip_path in zip_paths:
        with zipfile.ZipFile(zip_path) as zf:
            for row in _read_tsv(zf, "INFOTABLE.tsv"):
                accession = row["ACCESSION_NUMBER"]
                period = accession_period.get(accession)
                if period is None:
                    continue
                parsed = _share_row(row)
                if parsed is None or parsed[0] not in cusips:
                    continue
                cusip, shares, value = parsed
                holders = positions.setdefault((period, cusip), {})
                slot = holders.setdefault(accession_cik[accession], [0.0, 0.0])
                slot[0] += shares
                slot[1] += value
    return positions


# ---------------------------------------------------------------------------
# CUSIP -> ticker
# ---------------------------------------------------------------------------


class CusipMapper:
    """CUSIP -> ticker via OpenFIGI, cached on disk. Unknown CUSIPs cache as None."""

    def __init__(
        self,
        cache_path: Path,
        *,
        post: Callable = requests.post,
        sleep: Callable[[float], None] = time.sleep,
        pause: float = OPENFIGI_PAUSE_SECONDS,
    ):
        self.cache_path = Path(cache_path)
        self._post = post
        self._sleep = sleep
        self._pause = pause
        self.cache: dict[str, str | None] = {}
        if self.cache_path.exists():
            try:
                self.cache = json.loads(self.cache_path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                self.cache = {}

    def map(self, cusips: Iterable[str]) -> dict[str, str | None]:
        wanted = list(dict.fromkeys(c.upper() for c in cusips))
        missing = [c for c in wanted if c not in self.cache]
        for start in range(0, len(missing), OPENFIGI_JOBS_PER_REQUEST):
            batch = missing[start : start + OPENFIGI_JOBS_PER_REQUEST]
            if start:
                self._sleep(self._pause)
            results = self._request(batch)
            if results is None:
                break  # service unavailable: keep what we have, map the rest next run
            for cusip, result in zip(batch, results):
                self.cache[cusip] = _ticker_from_figi(result)
            self._save()
        return {c: self.cache.get(c) for c in wanted}

    def _request(self, batch: list[str]) -> list | None:
        jobs = [{"idType": "ID_CUSIP", "idValue": c, "exchCode": "US"} for c in batch]
        for _attempt in range(3):
            try:
                resp = self._post(OPENFIGI_URL, json=jobs, timeout=30)
            except (requests.RequestException, OSError):
                return None
            if resp.status_code == 429:
                self._sleep(float(resp.headers.get("ratelimit-reset", 60) or 60))
                continue
            if resp.status_code != 200:
                return None
            try:
                results = resp.json()
            except ValueError:
                return None
            if isinstance(results, list) and len(results) == len(batch):
                return results
            return None
        return None

    def _save(self) -> None:
        self.cache_path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.cache_path.with_suffix(".tmp")
        tmp.write_text(json.dumps(self.cache, indent=0, sort_keys=True), encoding="utf-8")
        tmp.replace(self.cache_path)


def _ticker_from_figi(result: dict) -> str | None:
    data = result.get("data") if isinstance(result, dict) else None
    if not data:
        return None
    for item in data:
        ticker = item.get("ticker")
        if ticker:
            return str(ticker).replace("/", ".").upper()
    return None


# ---------------------------------------------------------------------------
# S&P 500 constituents
# ---------------------------------------------------------------------------


def load_constituents(
    cache_path: Path, *, get: Callable = requests.get
) -> dict[str, dict[str, str]]:
    """Ticker -> {"name", "sector"}; falls back to the cached copy when offline."""
    text = None
    try:
        resp = get(CONSTITUENTS_URL, timeout=30)
        resp.raise_for_status()
        text = resp.text
        cache_path.parent.mkdir(parents=True, exist_ok=True)
        cache_path.write_text(text, encoding="utf-8")
    except (requests.RequestException, OSError):
        if cache_path.exists():
            text = cache_path.read_text(encoding="utf-8")
    if not text:
        return {}
    members = {}
    for row in csv.DictReader(io.StringIO(text)):
        symbol = (row.get("Symbol") or "").strip().upper()
        if symbol:
            members[symbol] = {
                "name": (row.get("Security") or "").strip(),
                "sector": (row.get("GICS Sector") or "").strip(),
            }
    return members


# ---------------------------------------------------------------------------
# Flows
# ---------------------------------------------------------------------------


def median_price(holders: dict[str, list[float]]) -> float | None:
    """Median of the managers' own prices (value / shares)."""
    prices = [value / shares for shares, value in holders.values() if shares > 0 and value > 0]
    return statistics.median(prices) if prices else None


def bad_holders(holders: dict[str, list[float]], price: float | None) -> set[str]:
    """Managers whose own price lies outside PRICE_BAND x the median price."""
    if not price:
        return set()
    low, high = PRICE_BAND[0] * price, PRICE_BAND[1] * price
    bad = set()
    for cik, (shares, value) in holders.items():
        if shares <= 0:
            continue
        own = value / shares
        if not low <= own <= high:
            bad.add(cik)
    return bad


def split_factor(share_ratio: float | None, price_ratio: float | None) -> float:
    """Detected split ratio (new shares per old share), or 1.0 when none.

    share_ratio: median over managers of later / earlier shares.
    price_ratio: earlier median price / later median price.
    A split shows as both ratios moving together, by at least SPLIT_MIN_RATIO.
    """
    if not share_ratio or not price_ratio or share_ratio <= 0 or price_ratio <= 0:
        return 1.0
    big_move = share_ratio >= SPLIT_MIN_RATIO or share_ratio <= 1 / SPLIT_MIN_RATIO
    if big_move and abs(share_ratio / price_ratio - 1) <= SPLIT_TOLERANCE:
        return round(share_ratio, 4)
    return 1.0


def cusip_flow(prev: dict[str, list[float]], curr: dict[str, list[float]]) -> dict | None:
    """Flow of one security between two quarters, from the managers' holdings."""
    rough_prev, rough_curr = median_price(prev), median_price(curr)
    if not rough_prev or not rough_curr:
        return None
    excluded = bad_holders(prev, rough_prev) | bad_holders(curr, rough_curr)
    managers = (set(prev) | set(curr)) - excluded
    # price again from the clean holdings only (a bad row skews a small median)
    price_prev = median_price({c: v for c, v in prev.items() if c in managers}) or rough_prev
    price_curr = median_price({c: v for c, v in curr.items() if c in managers}) or rough_curr

    ratios = [
        curr[c][0] / prev[c][0]
        for c in managers
        if c in prev and c in curr and prev[c][0] > 0 and curr[c][0] > 0
    ]
    share_ratio = statistics.median(ratios) if ratios else None
    factor = split_factor(share_ratio, price_prev / price_curr)

    shares_prev = sum(prev[c][0] for c in managers if c in prev)
    shares_curr = sum(curr[c][0] for c in managers if c in curr) / factor
    if shares_prev <= 0:
        return None
    change = shares_curr - shares_prev
    return {
        "split_factor": factor,
        "price": price_curr,
        "base_value_usd": shares_prev * price_curr,
        "flow_usd": change * price_curr,
        "managers": len(managers),
        "excluded_rows": len(excluded),
    }


def _merge_holders(groups: Iterable[dict[str, list[float]]]) -> dict[str, list[float]]:
    merged: dict[str, list[float]] = {}
    for holders in groups:
        for cik, (shares, value) in holders.items():
            slot = merged.setdefault(cik, [0.0, 0.0])
            slot[0] += shares
            slot[1] += value
    return merged


def compute_stock_flows(
    positions: dict[tuple[date, str], dict[str, list[float]]],
    periods: tuple[date, date],
    cusip_ticker: dict[str, str | None],
    members: dict[str, dict[str, str]],
) -> list[dict]:
    """Per S&P 500 ticker: share change of the same managers, valued at the latest price.

    All CUSIPs that map to one ticker are combined first, so a security that got
    a new CUSIP (old one held earlier, new one later) is one continuous holding.
    """
    prev_period, curr_period = periods
    cusips_by_ticker: dict[str, list[str]] = {}
    for cusip, ticker in cusip_ticker.items():
        if ticker and ticker in members:
            cusips_by_ticker.setdefault(ticker, []).append(cusip)

    flows = []
    for ticker, cusips in sorted(cusips_by_ticker.items()):
        prev = _merge_holders(positions.get((prev_period, c), {}) for c in cusips)
        curr = _merge_holders(positions.get((curr_period, c), {}) for c in cusips)
        flow = cusip_flow(prev, curr)
        if flow is None or flow["base_value_usd"] <= 0:
            continue
        flows.append(
            {
                "ticker": ticker,
                "name": members[ticker]["name"],
                "sector": SECTOR_NAME.get(members[ticker]["sector"], members[ticker]["sector"]),
                "split_factor": flow["split_factor"],
                "price": round(flow["price"], 4),
                "base_value_usd": flow["base_value_usd"],
                "flow_usd": flow["flow_usd"],
                "flow_pct": round(flow["flow_usd"] / flow["base_value_usd"] * 100, 3),
                "excluded_rows": flow["excluded_rows"],
            }
        )
    return flows


def split_outliers(flows: list[dict]) -> tuple[list[dict], list[dict]]:
    """(counted, outliers): stocks beyond +/-OUTLIER_FLOW_PCT are data problems."""
    counted = [f for f in flows if abs(f["flow_pct"]) <= OUTLIER_FLOW_PCT]
    outliers = [f for f in flows if abs(f["flow_pct"]) > OUTLIER_FLOW_PCT]
    return counted, outliers


def summarize(flows: list[dict]) -> dict:
    """Net flow % overall and per sector (flow USD / earlier holding value at latest price)."""
    sectors: dict[str, list[float]] = {}
    for f in flows:
        slot = sectors.setdefault(f["sector"], [0.0, 0.0])
        slot[0] += f["flow_usd"]
        slot[1] += f["base_value_usd"]
    base = sum(s[1] for s in sectors.values())
    net = sum(s[0] for s in sectors.values()) / base * 100 if base else 0.0
    sector_flows = {
        name: round(flow / value * 100, 3)
        for name, (flow, value) in sorted(sectors.items())
        if value > 0
    }
    return {"net_flow_pct": round(net, 3), "sector_flows": sector_flows}


def classify_direction(net_flow_pct: float) -> str:
    if net_flow_pct >= STRONG_FLOW_PCT:
        return "strong_buying"
    if net_flow_pct >= FLOW_PCT:
        return "buying"
    if net_flow_pct <= -STRONG_FLOW_PCT:
        return "strong_selling"
    if net_flow_pct <= -FLOW_PCT:
        return "selling"
    return "neutral"


# ---------------------------------------------------------------------------
# Report
# ---------------------------------------------------------------------------


def quarter_label(period: date) -> str:
    return f"{period.year}Q{(period.month - 1) // 3 + 1}"


def build_report(
    data_sets: list[DataSet],
    *,
    mapper: CusipMapper,
    members: dict[str, dict[str, str]],
    top_cusips: int = 1500,
    today: date | None = None,
    log: Callable[[str], None] = print,
) -> dict:
    if len(data_sets) < 2:
        raise ValueError("need two SEC 13F ZIPs in the data folder (see README.md there)")
    older, newer = data_sets[-2], data_sets[-1]
    zips = [older.path, newer.path]
    today = today or date.today()

    log(f"Reading filings: {older.path.name}, {newer.path.name}")
    filings_older = read_filings(older.path)
    filings_newer = read_filings(newer.path)
    filings = filings_older + filings_newer
    periods = (main_period(filings_older), main_period(filings_newer))
    if periods[0] >= periods[1]:
        raise ValueError(f"ZIPs do not cover two consecutive quarters: {periods}")

    log("Pass 1 of 2: checking filings are complete (large files, about a minute)...")
    candidates_by_acc = {f.accession: f.period for f in filings if f.period in periods}
    row_counts, value_by_cusip = scan_holdings(zips, candidates_by_acc)
    selected = select_filings(filings, periods, row_counts)
    incomplete = sum(
        1
        for f in filings
        if f.period in periods and not is_complete(f, row_counts.get(f.accession, 0))
    )
    accession_cik = {f.accession: f.cik for f in filings}
    managers = len(selected) // 2
    log(
        f"Quarters {periods[0]} -> {periods[1]}: {managers} managers with complete filings "
        f"for both ({incomplete} incomplete filings skipped)"
    )

    candidates = [c for c, _v in value_by_cusip.most_common(top_cusips)]
    log(f"Mapping {len(candidates)} largest securities to tickers (OpenFIGI, cached)...")
    cusip_ticker = mapper.map(candidates)
    wanted = {c for c, t in cusip_ticker.items() if t and t in members}

    log(f"Pass 2 of 2: collecting holdings of {len(wanted)} S&P 500 securities...")
    positions = collect_positions(zips, selected, accession_cik, wanted)

    all_flows = compute_stock_flows(positions, periods, cusip_ticker, members)
    flows, outliers = split_outliers(all_flows)
    summary = summarize(flows)
    direction = classify_direction(summary["net_flow_pct"])
    unmapped = sum(1 for c in candidates if c not in mapper.cache)

    ranked = sorted(flows, key=lambda f: f["flow_usd"])

    def brief(f):
        return {k: f[k] for k in ("ticker", "name", "sector", "flow_pct")} | {
            "flow_usd_millions": round(f["flow_usd"] / 1e6, 1)
        }

    notes = [
        "Source: SEC Form 13F data sets, downloaded by hand. Holdings are reported up to "
        "45 days after each quarter end, so this shows what big investors did months ago.",
        "Same managers in both quarters; latest complete 13F-HR per quarter (restatements "
        "replace originals, incomplete filings skipped); shares only (options and bonds "
        "excluded); holdings with an impossible price dropped.",
        "Flow = change in shares x latest median price, as % of the earlier holding.",
    ]
    if unmapped:
        notes.append(
            f"{unmapped} securities could not be mapped yet (OpenFIGI unavailable); "
            "the next run maps them."
        )

    return {
        "schema": "institutional_13f_flows/v1",
        "report_type": "institutional_13f_flows",
        "generated_at": datetime.now().isoformat(timespec="seconds"),
        "source": "SEC Form 13F data sets",
        "zip_files": [older.path.name, newer.path.name],
        "quarter_prev": periods[0].isoformat(),
        "quarter_curr": periods[1].isoformat(),
        "data_age_days": (today - periods[1]).days,
        "managers_compared": managers,
        "incomplete_filings_skipped": incomplete,
        "stocks_covered": len(flows),
        "sp500_members": len(members),
        "flow_direction": direction,
        "net_flow_pct": summary["net_flow_pct"],
        "sector_flows": summary["sector_flows"],
        "top_buys": [brief(f) for f in reversed(ranked[-10:])],
        "top_sells": [brief(f) for f in ranked[:10]],
        "splits_adjusted": [
            {"ticker": f["ticker"], "factor": f["split_factor"]}
            for f in flows
            if f["split_factor"] != 1.0
        ],
        "rows_dropped_bad_price": sum(f["excluded_rows"] for f in all_flows),
        "outliers_not_counted": [
            {"ticker": f["ticker"], "name": f["name"], "flow_pct": f["flow_pct"]} for f in outliers
        ],
        "thresholds": {"buying_pct": FLOW_PCT, "strong_pct": STRONG_FLOW_PCT},
        "notes": notes,
    }


DIRECTION_TEXT = {
    "strong_buying": "Big investors bought clearly more S&P 500 shares than they sold",
    "buying": "Big investors bought somewhat more S&P 500 shares than they sold",
    "neutral": "Big investors bought and sold about the same amount",
    "selling": "Big investors sold somewhat more S&P 500 shares than they bought",
    "strong_selling": "Big investors sold clearly more S&P 500 shares than they bought",
}


def _split_label(factor: float) -> str:
    return f"{factor:.3g}:1" if factor >= 1 else f"1:{1 / factor:.3g}"


def render_markdown(report: dict) -> str:
    lines = [
        f"# Big-Investor Flows (SEC 13F) - {quarter_label(date.fromisoformat(report['quarter_curr']))}",
        "",
        "**What this is:** every quarter, investment firms managing over $100M must tell the "
        "SEC which US stocks they hold (Form 13F). Comparing two quarters shows whether these "
        "big investors were buying or selling.",
        "",
        f"**Compared:** holdings on {report['quarter_prev']} vs {report['quarter_curr']} "
        f"({report['managers_compared']:,} firms with complete filings both times, "
        f"{report['stocks_covered']} of {report['sp500_members']} S&P 500 stocks)",
        f"**Data age:** {report['data_age_days']} days after the later quarter end. "
        "This is slow data: it describes what happened months ago.",
        "",
        f"## Result: {report['flow_direction'].replace('_', ' ')}",
        "",
        f"{DIRECTION_TEXT[report['flow_direction']]}: net flow **{report['net_flow_pct']:+.2f}%** "
        "of what they held before (above "
        f"+{report['thresholds']['buying_pct']}% counts as buying, above "
        f"+{report['thresholds']['strong_pct']}% as strong buying; the same below zero for selling).",
        "",
        "## By sector",
        "",
        "| Sector | Net flow | Meaning |",
        "|---|---:|---|",
    ]
    for sector, pct in sorted(report["sector_flows"].items(), key=lambda kv: -kv[1]):
        meaning = classify_direction(pct).replace("_", " ")
        lines.append(f"| {sector} | {pct:+.2f}% | {meaning} |")
    for title, key in (("Most bought", "top_buys"), ("Most sold", "top_sells")):
        lines += [
            "",
            f"## {title} (in US$ millions)",
            "",
            "| Stock | Sector | US$ M | % of holding |",
            "|---|---|---:|---:|",
        ]
        for item in report[key]:
            lines.append(
                f"| {item['ticker']} ({item['name']}) | {item['sector']} | "
                f"{item['flow_usd_millions']:+,.1f} | {item['flow_pct']:+.2f}% |"
            )
    if report["splits_adjusted"]:
        splits = ", ".join(
            f"{s['ticker']} ({_split_label(s['factor'])})" for s in report["splits_adjusted"]
        )
        lines += ["", f"**Stock splits corrected:** {splits}"]
    lines += [
        "",
        f"**Data cleaning:** {report['incomplete_filings_skipped']} incomplete filings skipped, "
        f"{report['rows_dropped_bad_price']} holdings with an impossible price dropped.",
    ]
    if report["outliers_not_counted"]:
        odd = ", ".join(
            f"{o['ticker']} ({o['name']}, {o['flow_pct']:+,.0f}%)"
            for o in report["outliers_not_counted"]
        )
        lines += [
            "",
            f"**Not counted (change too large to be real buying or selling, likely a corporate "
            f"action the data does not show):** {odd}",
        ]
    lines += ["", "## Notes", ""] + [f"- {n}" for n in report["notes"]]
    lines += ["", f"Files: {', '.join(report['zip_files'])}", ""]
    return "\n".join(lines)


def output_paths(output_dir: Path, quarter_curr: date) -> tuple[Path, Path]:
    stem = f"institutional_13f_flows_{quarter_label(quarter_curr)}"
    return output_dir / f"{stem}.json", output_dir / f"{stem}.md"


def existing_report(output_dir: Path, data_sets: list[DataSet]) -> Path | None:
    """A report already built from the same two ZIPs, if any."""
    names = [d.path.name for d in data_sets[-2:]]
    for path in sorted(Path(output_dir).glob("institutional_13f_flows_*.json"), reverse=True):
        try:
            if json.loads(path.read_text(encoding="utf-8")).get("zip_files") == names:
                return path
        except (OSError, ValueError):
            continue
    return None


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--data-dir", type=Path, default=Path("data/sec-13f"))
    parser.add_argument("--output-dir", type=Path, default=Path("reports"))
    parser.add_argument("--state-dir", type=Path, default=Path("state/sec-13f"))
    parser.add_argument("--top-cusips", type=int, default=1500)
    parser.add_argument("--force", action="store_true", help="rebuild even if a report exists")
    parser.add_argument(
        "--until",
        type=date.fromisoformat,
        default=None,
        help="compare the two newest ZIPs whose window ends on or before this date "
        "(YYYY-MM-DD), e.g. to rebuild an older quarter pair",
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    data_sets = pick_pair(find_data_sets(args.data_dir), args.until)
    if len(data_sets) < 2:
        print(
            f"ERROR: need two SEC 13F ZIPs in {args.data_dir}"
            + (f" ending on or before {args.until}" if args.until else "")
            + ". "
            "Download them from https://www.sec.gov/data-research/sec-markets-data/"
            "form-13f-data-sets",
            file=sys.stderr,
        )
        return 1

    args.output_dir.mkdir(parents=True, exist_ok=True)
    if not args.force:
        found = existing_report(args.output_dir, data_sets)
        if found:
            print(f"Up to date: {found} (same ZIPs; use --force to rebuild)")
            print(f"JSON: {found}")
            return 0

    members = load_constituents(args.state_dir / "sp500_constituents.csv")
    if not members:
        print(
            "ERROR: S&P 500 constituents list unavailable (offline, no cached copy)",
            file=sys.stderr,
        )
        return 1
    mapper = CusipMapper(args.state_dir / "cusip_map.json")
    try:
        report = build_report(data_sets, mapper=mapper, members=members, top_cusips=args.top_cusips)
    except (ValueError, zipfile.BadZipFile, KeyError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1

    json_path, md_path = output_paths(args.output_dir, date.fromisoformat(report["quarter_curr"]))
    json_path.write_text(json.dumps(report, indent=2), encoding="utf-8")
    md_path.write_text(render_markdown(report), encoding="utf-8")
    print(
        f"Big-investor flows {report['quarter_prev']} -> {report['quarter_curr']}: "
        f"{report['flow_direction']} ({report['net_flow_pct']:+.2f}%)"
    )
    print(f"JSON: {json_path}")
    print(f"Markdown: {md_path}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
