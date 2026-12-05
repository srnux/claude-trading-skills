#!/usr/bin/env python3
"""Run a repo skill script as if it were a past moment (replay harness, manual use only).

Usage (from the repo root):
  python scripts/evals/sim_run.py --at 2026-12-04T09:30 [--tz America/New_York]
      [--partial-bar] [--fmp-dir DIR] -- <script.py> [args...]

* Freezes datetime.now()/utcnow() at --at (wall time in --tz, default New York).
  ``date`` is not swapped: _market_calendar checks ``type(x) is date`` strictly.
* Daily-bar histories from the generated FMPClient (fmp_client.py next to the
  target script, or in --fmp-dir) are cut to dates before the simulated session.
* Quotes are rebuilt from that cut history. Price: the last 5-minute close before
  --at when after 09:30 New York time (via intraday_fetch.py, run in a clean
  process), else the session open, else the prior close.
* --partial-bar appends the session-so-far bar (5-minute data up to --at), as a
  live mid-session run would see it.
* TraderMonty CSVs (breadth, uptrend) are cut to rows before the session; the
  uptrend sector snapshot is rebuilt for the prior session from the 11 sec_* rows.
* yfinance Ticker.history / download results are cut the same way.

Not point-in-time (stated limits): live overnight VIX, prediction-market odds,
FX, analyst targets, earnings dates, news searches without a date window.
Write outputs to a separate folder (e.g. reports/sim_<date>/) and copy state/
before running anything that writes state.
"""

from __future__ import annotations

import csv
import datetime as _dt
import io
import os
import runpy
import sys
from zoneinfo import ZoneInfo

args = sys.argv[1:]
if "--" not in args:
    sys.exit(__doc__)
sep = args.index("--")
opts, target = args[:sep], args[sep + 1 :]
at_str = opts[opts.index("--at") + 1]
tz = ZoneInfo(opts[opts.index("--tz") + 1]) if "--tz" in opts else ZoneInfo("America/New_York")
SIM = _dt.datetime.fromisoformat(at_str).replace(tzinfo=tz)
SESSION = SIM.astimezone(ZoneInfo("America/New_York")).date()
AFTER_OPEN = SIM.astimezone(ZoneInfo("America/New_York")).time() >= _dt.time(9, 30)
SESSION_ISO = SESSION.isoformat()
PARTIAL = "--partial-bar" in opts
INTRADAY: dict[str, dict | None] = {}
LOG = []
SESSION_OPEN: dict[str, float] = {}

# Compiled extensions (pandas, numpy) bind the real datetime types at import and
# crash if they first load after the swap below, so load them now.
for _m in ("numpy", "pandas", "yfinance", "requests", "urllib3"):
    try:
        __import__(_m)
    except Exception:
        pass

_RealDT = _dt.datetime


class FakeDateTime(_RealDT):
    @classmethod
    def now(cls, tz=None):
        r = SIM.astimezone(tz) if tz else SIM.astimezone().replace(tzinfo=None)
        return cls(r.year, r.month, r.day, r.hour, r.minute, r.second, r.microsecond, r.tzinfo)

    @classmethod
    def utcnow(cls):
        r = SIM.astimezone(_dt.timezone.utc)
        return cls(r.year, r.month, r.day, r.hour, r.minute, r.second)

    @classmethod
    def today(cls):
        return cls.now()


_dt.datetime = FakeDateTime
# date is NOT swapped: _market_calendar checks `type(x) is date` strictly, and the
# relevant skills call date.today() only behind an explicit as-of value.


# ---------------------------------------------------------------- CSV cuts
def _cut_csv(text: str, date_col: str) -> str:
    reader = csv.DictReader(io.StringIO(text))
    out = io.StringIO()
    w = csv.DictWriter(out, fieldnames=reader.fieldnames, lineterminator="\n")
    w.writeheader()
    kept = dropped = 0
    for row in reader:
        if (row.get(date_col) or "")[:10] < SESSION_ISO:
            w.writerow(row)
            kept += 1
        else:
            dropped += 1
    LOG.append(f"csv cut {date_col}: kept {kept}, dropped {dropped}")
    return out.getvalue()


import requests  # noqa: E402

_orig_request = requests.Session.request


def _patched_request(self, method, url, *a, **kw):
    u = str(url)
    if "uptrend-dashboard" in u and "sector_summary" in u:
        # The live snapshot is dated today; rebuild it for the last session before SIM
        # from the 11 sec_* rows of the timeseries, in the same CSV format.
        resp = _orig_request(self, method, url, *a, **kw)
        ts = _orig_request(
            self,
            "GET",
            "https://raw.githubusercontent.com/tradermonty/uptrend-dashboard/main/data/"
            "uptrend_ratio_timeseries.csv",
            timeout=30,
        )
        latest = {}
        for row in csv.DictReader(io.StringIO(ts.text)):
            ws = row["worksheet"]
            if ws.startswith("sec_") and row["date"] < SESSION_ISO:
                if ws not in latest or row["date"] > latest[ws]["date"]:
                    latest[ws] = row
        names = {
            "sec_basicmaterials": "Basic Materials",
            "sec_communicationservices": "Communication Services",
            "sec_consumercyclical": "Consumer Cyclical",
            "sec_consumerdefensive": "Consumer Defensive",
            "sec_energy": "Energy",
            "sec_financial": "Financial",
            "sec_healthcare": "Healthcare",
            "sec_industrials": "Industrials",
            "sec_realestate": "Real Estate",
            "sec_technology": "Technology",
            "sec_utilities": "Utilities",
        }
        out = io.StringIO()
        w = csv.writer(out, lineterminator="\n")
        w.writerow(["Sector", "Ratio", "10MA", "Trend", "Slope", "Status", "As Of", "Stale"])
        for ws, r in latest.items():
            ratio = float(r["ratio"])
            status = "Overbought" if ratio > 0.37 else "Oversold" if ratio < 0.097 else "Normal"
            w.writerow(
                [
                    names.get(ws, ws),
                    r["ratio"],
                    r["ma_10"],
                    r["trend"].capitalize(),
                    r["slope"],
                    status,
                    r["date"],
                    "False",
                ]
            )
        resp._content = out.getvalue().encode("utf-8")
        resp.status_code = 200
        LOG.append(f"sector_summary.csv rebuilt from {len(latest)} sec_* rows before {SESSION_ISO}")
        return resp
    resp = _orig_request(self, method, url, *a, **kw)
    if method.upper() == "GET" and resp.ok:
        col = None
        if "market_breadth_data.csv" in u:
            col = "Date"
        elif "uptrend_ratio_timeseries.csv" in u:
            col = "date"
        if col:
            resp._content = _cut_csv(resp.text, col).encode("utf-8")
            resp.encoding = "utf-8"
    return resp


requests.Session.request = _patched_request


# ------------------------------------------------------------ yfinance cut
def _patch_yfinance():
    try:
        import yfinance as yf
    except Exception:
        return
    orig_hist = yf.Ticker.history

    def hist(self, *a, **kw):
        df = orig_hist(self, *a, **kw)
        try:
            if df is not None and len(df):
                idx = df.index
                dates = [d.date().isoformat() if hasattr(d, "date") else str(d)[:10] for d in idx]
                for d, (_, row) in zip(dates, df.iterrows()):
                    if d == SESSION_ISO and "Open" in row and row["Open"] == row["Open"]:
                        SESSION_OPEN[str(self.ticker).upper()] = float(row["Open"])
                mask = [d < SESSION_ISO for d in dates]
                df = df[mask]
        except Exception as e:  # pragma: no cover
            LOG.append(f"yf cut failed: {e}")
        return df

    yf.Ticker.history = hist
    global _yf_session_open

    def _yf_session_open(sym):
        try:
            nxt = (SIM + _dt.timedelta(days=4)).date().isoformat()
            df = orig_hist(yf.Ticker(sym), start=SESSION_ISO, end=nxt, auto_adjust=False)
            for idx, row in df.iterrows():
                if str(idx)[:10] == SESSION_ISO:
                    return float(row["Open"])
        except Exception as e:
            LOG.append(f"yf session open {sym} failed: {e}")
        return None

    orig_dl = yf.download
    yf._sim_orig_download = orig_dl

    def dl(*a, **kw):
        df = orig_dl(*a, **kw)
        try:
            if df is not None and len(df):
                dates = [str(d)[:10] for d in df.index]
                df = df[[d < SESSION_ISO for d in dates]]
        except Exception as e:  # pragma: no cover
            LOG.append(f"yf dl cut failed: {e}")
        return df

    yf.download = dl


_patch_yfinance()


def _yf_sym(sym):
    return sym.replace(".", "-")


def _intraday(syms):
    """Session-so-far bar per symbol from 5-minute bars that closed by SIM."""
    todo = [s for s in syms if s not in INTRADAY]
    if not todo or not AFTER_OPEN:
        return {s: INTRADAY.get(s) for s in syms}
    import json
    import subprocess

    helper = os.path.join(os.path.dirname(os.path.abspath(__file__)), "intraday_fetch.py")
    for i in range(0, len(todo), 100):
        chunk = todo[i : i + 100]
        try:
            r = subprocess.run(
                [sys.executable, "-I", helper, SIM.isoformat(), *chunk],
                capture_output=True,
                text=True,
                timeout=300,
            )
            got = json.loads(r.stdout.strip().splitlines()[-1])
        except Exception as e:
            LOG.append(f"intraday fetch failed: {e}")
            got = {}
        for sym in chunk:
            INTRADAY[sym] = got.get(sym)
        LOG.append(f"intraday: {sum(1 for x in chunk if INTRADAY[x])}/{len(chunk)} symbols")
    return {s: INTRADAY.get(s) for s in syms}


# ------------------------------------------------------------ FMPClient cut
def _patch_fmp(mod):
    C = mod.FMPClient
    orig_hist = C.get_historical_prices
    session_open = SESSION_OPEN

    def get_historical_prices(self, symbol, days=365, purpose="levels"):
        data = orig_hist(self, symbol, days=days, purpose=purpose)
        LOG.append(
            f"bars {purpose} {symbol}: {getattr(self, 'last_route_source', None)}"
            + (f" notes={self.last_route_notes}" if getattr(self, "last_route_notes", None) else "")
        )
        if not data or "historical" not in data:
            return data
        rows = data["historical"]
        for r in rows:
            if str(r.get("date", ""))[:10] == SESSION_ISO and r.get("open"):
                session_open[symbol] = float(r["open"])
        cut = [r for r in rows if str(r.get("date", ""))[:10] < SESSION_ISO]
        if PARTIAL and AFTER_OPEN and cut:
            bar = _intraday([symbol]).get(symbol)
            if bar:
                pb = {"date": SESSION_ISO, **bar, "adjClose": bar["close"]}
                newest_first = str(cut[0]["date"]) > str(cut[-1]["date"])
                cut = [pb] + cut if newest_first else cut + [pb]
        out = dict(data)
        out["historical"] = cut
        return out

    def _quote(self, sym):
        d = get_historical_prices(self, sym, days=260)
        rows = (d or {}).get("historical") or []
        if not rows:
            return None
        rows = sorted(rows, key=lambda r: str(r["date"]), reverse=True)
        rows = [r for r in rows if str(r["date"])[:10] < SESSION_ISO]
        bar = _intraday([sym]).get(sym) if AFTER_OPEN else None
        if bar:
            session_open[sym] = bar["close"]
        last = rows[0]
        if AFTER_OPEN and sym not in session_open:
            o = _yf_session_open(sym)
            if o:
                session_open[sym] = o
        price = session_open.get(sym) if AFTER_OPEN else None
        src = "intraday_5m" if bar else "session_open"
        if price is None:
            price, src = last["close"], "prior_close"
        prev = last["close"]
        w = rows[:252]
        q = {
            "symbol": sym,
            "price": price,
            "open": price,
            "previousClose": prev,
            "change": price - prev,
            "changesPercentage": (price - prev) / prev * 100 if prev else None,
            "volume": 0,
            "avgVolume": sum(r.get("volume") or 0 for r in rows[:50]) / max(1, len(rows[:50])),
            "yearHigh": max([r["high"] for r in w] + [price]),
            "yearLow": min([r["low"] for r in w] + [price]),
            "priceAvg50": sum(r["close"] for r in rows[:50]) / len(rows[:50]),
            "priceAvg200": sum(r["close"] for r in rows[:200]) / len(rows[:200]),
            "date": SESSION_ISO,
            "dataSource": f"sim:{src}",
        }
        LOG.append(f"quote {sym}: {src} {price}")
        return q

    def get_quote(self, symbols):
        out = [q for s in symbols.split(",") if s and (q := _quote(self, s))]
        return out or None

    def get_batch_quotes(self, symbols):
        _intraday(list(symbols))
        return {s: q for s in symbols if (q := _quote(self, s))}

    C.get_historical_prices = get_historical_prices
    C.get_quote = get_quote
    C.get_batch_quotes = get_batch_quotes
    LOG.append(f"patched FMPClient in {mod.__file__}")


script = os.path.abspath(target[0])
sdir = os.path.dirname(script)
sys.path.insert(0, sdir)
sys.argv = [script] + target[1:]
if "--fmp-dir" in opts:
    sdir = os.path.abspath(opts[opts.index("--fmp-dir") + 1])
    sys.path.insert(0, sdir)
if os.path.exists(os.path.join(sdir, "fmp_client.py")):
    import importlib

    _patch_fmp(importlib.import_module("fmp_client"))

print(
    f"[sim] clock frozen at {SIM.isoformat()} (session {SESSION_ISO}, after_open={AFTER_OPEN})",
    file=sys.stderr,
)
code = 0
try:
    runpy.run_path(script, run_name="__main__")
except SystemExit as e:
    code = e.code if isinstance(e.code, int) else (0 if e.code is None else 1)
finally:
    seen = set()
    for line in LOG:
        if line not in seen:
            seen.add(line)
            print("[sim] " + line, file=sys.stderr)
sys.exit(code)
