"""Clean-clock helper: session-so-far bars from 5-minute data. argv: SIM_ISO SYM..."""

import json
import sys

import pandas as pd
import yfinance as yf

sim = pd.Timestamp(sys.argv[1])
session = sim.tz_convert("America/New_York").date()
syms = sys.argv[2:]
ymap = {s.replace(".", "-"): s for s in syms}
out = {}
df = yf.download(
    list(ymap),
    start=session.isoformat(),
    end=(session + pd.Timedelta(days=1)).isoformat(),
    interval="5m",
    group_by="ticker",
    progress=False,
    auto_adjust=False,
    threads=True,
)
for y, s in ymap.items():
    try:
        sub = (
            df[y]
            if len(ymap) > 1
            else (df.droplevel(0, axis=1) if hasattr(df.columns, "levels") else df)
        )
        sub = sub.dropna(subset=["Close"])
        idx = sub.index.tz_convert("America/New_York")
        sub = sub[(idx.date == session) & (sub.index <= sim - pd.Timedelta(minutes=5))]
        out[s] = (
            None
            if not len(sub)
            else {
                "open": float(sub["Open"].iloc[0]),
                "high": float(sub["High"].max()),
                "low": float(sub["Low"].min()),
                "close": float(sub["Close"].iloc[-1]),
                "volume": int(sub["Volume"].sum()),
            }
        )
    except Exception:
        out[s] = None
print(json.dumps(out))
