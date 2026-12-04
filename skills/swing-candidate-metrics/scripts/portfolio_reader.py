"""Read the holdings table of a portfolio Markdown file into tradable symbols.

The file has a ``## Brokerage`` section whose table has the columns
``Instrument | Ticker | Type | ... | Weight``. Trade Republic names and codes are mapped to
symbols the data layer can fetch with the tables in ``references/symbol-map.md``:

- ``Stock (US)`` keeps the US ticker; a pair ``ABC / XYZ`` (German code next to the US
  ticker) resolves to the US side.
- ``Stock (DE)`` and ``ETF`` become ``<TICKER>.DE`` (Xetra); ``Stock (DK)`` becomes
  ``<TICKER>.CO``. Non-US symbols route via ``eu_bars`` (yfinance).
- Rows that cannot be mapped are kept with ``ticker: None`` and a ``note``.

Other sections (crypto, totals, notes) are ignored. Stdlib only.
"""

from __future__ import annotations

import re
from pathlib import Path

DEFAULT_MAPPING = Path(__file__).resolve().parents[1] / "references" / "symbol-map.md"

# Used when references/symbol-map.md is missing or has no "Type rules" table.
_DEFAULT_TYPE_RULES = {
    "stock (us)": ("", "US"),
    "stock (de)": (".DE", "XETRA"),
    "stock (dk)": (".CO", "CPH"),
    "etf": (".DE", "XETRA"),
}
_SYMBOL_RE = re.compile(r"^[A-Z0-9][A-Z0-9.\-]{0,11}$")
_TOTAL_RE = re.compile(r"\btotals?\b", re.IGNORECASE)


def _cells(line: str) -> list:
    return [c.strip() for c in line.strip().strip("|").split("|")]


def _is_rule(line: str) -> bool:
    return bool(re.fullmatch(r"\|?[\s|:\-]+\|?", line.strip()))


def _section_tables(text: str, heading: str) -> list:
    """Rows (header-keyed dicts) of the first table under ``## <heading>``."""
    lines = text.splitlines()
    inside = False
    header = None
    rows = []
    for line in lines:
        stripped = line.strip()
        if stripped.startswith("## "):
            if inside and header:
                break
            inside = stripped[3:].strip().lower() == heading.lower()
            continue
        if not inside:
            continue
        if not stripped.startswith("|"):
            if header:
                break
            continue
        if _is_rule(stripped):
            continue
        cells = _cells(stripped)
        if header is None:
            header = [c.lower() for c in cells]
            continue
        cells += [""] * (len(header) - len(cells))
        rows.append(dict(zip(header, cells)))
    return rows


def load_mapping(path=None) -> tuple:
    """(type rules {type: (suffix, venue)}, overrides {instrument: symbol})."""
    path = Path(path) if path else DEFAULT_MAPPING
    try:
        text = path.read_text(encoding="utf-8")
    except OSError:
        return dict(_DEFAULT_TYPE_RULES), {}
    rules = {}
    for row in _section_tables(text, "Type rules"):
        kind = row.get("type", "").strip().lower()
        if kind:
            rules[kind] = (row.get("suffix", "").strip(), row.get("venue", "").strip() or None)
    overrides = {}
    for row in _section_tables(text, "Overrides"):
        name = row.get("instrument", "").strip()
        symbol = row.get("symbol", "").strip().upper()
        if name and symbol:
            overrides[name] = symbol
    return rules or dict(_DEFAULT_TYPE_RULES), overrides


def _clean(text: str) -> str:
    return text.replace("`", "").replace("*", "").strip()


def _pick_pair(raw: str) -> tuple:
    """The US side of ``ABC / XYZ`` and a note when the pick was a guess."""
    sides = [s.strip().upper() for s in raw.split("/") if s.strip()]
    if len(sides) != 2:
        return (sides[0] if sides else None), None
    a, b = sides
    a_digit, b_digit = any(c.isdigit() for c in a), any(c.isdigit() for c in b)
    if a_digit != b_digit:
        return (b if a_digit else a), None
    if len(a) != len(b):
        return max(a, b, key=len), None
    return a, f"pair '{raw}' is ambiguous; picked {a} (add an override in symbol-map.md)"


def _weight(text: str):
    match = re.search(r"-?\d+(?:[.,]\d+)?", text or "")
    return float(match.group(0).replace(",", ".")) if match else None


def _map_row(row: dict, rules: dict, overrides: dict) -> dict | None:
    name = _clean(row.get("instrument", ""))
    raw_ticker = _clean(row.get("ticker", ""))
    kind = _clean(row.get("type", ""))
    if not name or _TOTAL_RE.search(name):
        return None  # total rows are not holdings
    if not kind and not raw_ticker and name not in overrides:
        return None  # separator / subtotal rows: neither a type nor a ticker
    out = {
        "name": name,
        "ticker": None,
        "weight": _weight(row.get("weight", "")),
        "venue": None,
        "type": kind or None,
        "note": None,
    }
    if name in overrides:
        symbol = overrides[name]
        out["ticker"] = symbol
        out["venue"] = "US" if "." not in symbol else rules.get(kind.lower(), ("", None))[1]
        out["note"] = "mapped by override"
        return out
    rule = rules.get(kind.lower())
    if rule is None:
        out["note"] = f"type '{kind or 'empty'}' has no rule in symbol-map.md; not fetched"
        return out
    suffix, venue = rule
    base, note = _pick_pair(raw_ticker) if "/" in raw_ticker else (raw_ticker.upper(), None)
    if not base or not _SYMBOL_RE.match(base):
        out["note"] = f"ticker '{raw_ticker}' is not a symbol; not fetched"
        return out
    out["ticker"] = base + suffix if suffix and not base.endswith(suffix) else base
    out["venue"] = venue
    out["note"] = note
    return out


def read_holdings(path, mapping_path=None) -> list:
    """Holdings of the ``## Brokerage`` table as ``{"name","ticker","weight","venue",...}``.

    A missing or unreadable file gives an empty list.
    """
    try:
        text = Path(path).read_text(encoding="utf-8")
    except OSError:
        return []
    rules, overrides = load_mapping(mapping_path)
    holdings = []
    for row in _section_tables(text, "Brokerage"):
        mapped = _map_row(row, rules, overrides)
        if mapped is not None:
            holdings.append(mapped)
    return holdings
