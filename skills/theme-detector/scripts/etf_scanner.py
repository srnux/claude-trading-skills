#!/usr/bin/env python3
"""
Theme Detector - ETF & Stock Metrics Scanner

Daily bars come from Alpaca (consolidated sip feed, batched, see
alpaca_bars.py) when ALPACA_API_KEY / ALPACA_SECRET_KEY are set, with a
per-symbol yfinance fallback for anything Alpaca does not return. Computes
RSI-14, 52-week distances and 20/60-day volume ratios from those bars.
P/E comes from yfinance (Alpaca carries no fundamentals).

FMP is not used here: its /stable quote has no P/E field and the
US-stocks plan refuses ETFs and some foreign US listings (402).
"""

import sys
from datetime import date, timedelta
from typing import Any, Optional

try:
    import pandas as pd
except ImportError:
    print("ERROR: pandas not found. Install with: pip install pandas", file=sys.stderr)
    sys.exit(1)

try:
    import yfinance as yf

    HAS_YFINANCE = True
except ImportError:
    HAS_YFINANCE = False


_OHLCV_FIELDS = {"Open", "High", "Low", "Close", "Adj Close", "Volume"}


def _flatten_single_ticker(data: Optional[pd.DataFrame]) -> Optional[pd.DataFrame]:
    """Drop the ticker level from a one-ticker yfinance download.

    yfinance >= 0.2.48 returns MultiIndex columns even for a single symbol:
    ('Volume', 'GLD') by default, ('GLD', 'Volume') with group_by='ticker'.
    Selecting data['Volume'] then yields a DataFrame, and float() on its mean
    fails. Keep the level that holds the OHLCV field names.
    """
    if data is None or not isinstance(data.columns, pd.MultiIndex):
        return data
    for level in range(data.columns.nlevels):
        values = data.columns.get_level_values(level)
        if set(values) & _OHLCV_FIELDS and values.nunique() == len(values):
            flat = data.copy()
            flat.columns = values
            return flat
    return data


def _frame_on_or_before(data: pd.DataFrame, as_of_date: date) -> pd.DataFrame:
    """Remove invalid and post-as-of rows from a provider DataFrame.

    ``Timestamp.date()`` intentionally preserves the provider row's displayed
    date for both timezone-aware and naive indexes. Numeric indexes are not
    dates and must not be silently interpreted as Unix nanoseconds.
    """
    if data is None or data.empty:
        return data
    keep: list[bool] = []
    for raw_index in data.index:
        if isinstance(raw_index, (bool, int, float, complex)):
            keep.append(False)
            continue
        try:
            timestamp = pd.Timestamp(raw_index)
        except (TypeError, ValueError):
            keep.append(False)
            continue
        keep.append(not pd.isna(timestamp) and timestamp.date() <= as_of_date)
    return data.loc[keep].copy()


class ETFScanner:
    """Scans ETFs and stocks for volume ratios and technical metrics.

    Alpaca bars first (when a client is given), yfinance per missing symbol.
    """

    def __init__(self, alpaca: Any = None, as_of_date: Optional[date] = None):
        self._cache: dict[str, pd.DataFrame] = {}
        self._alpaca = alpaca
        self._as_of_date = as_of_date
        self._stats: dict[str, dict[str, int]] = {
            ctx: {"alpaca_symbols": 0, "alpaca_missing": 0, "yf_calls": 0, "yf_fallbacks": 0}
            for ctx in ("stock", "etf")
        }

    def backend_stats(self) -> dict[str, Any]:
        """Backend usage: flat totals plus per-context (stock / etf) counts.

        alpaca_symbols: symbols served by Alpaca; alpaca_missing: symbols
        Alpaca was asked for but did not return; yf_calls: yfinance
        downloads; yf_fallbacks: batches where yfinance filled Alpaca gaps.
        """
        keys = ["alpaca_symbols", "alpaca_missing", "yf_calls", "yf_fallbacks"]
        flat = {k: self._stats["stock"][k] + self._stats["etf"][k] for k in keys}
        return {
            **flat,
            "alpaca_enabled": self._alpaca is not None,
            "stock": dict(self._stats["stock"]),
            "etf": dict(self._stats["etf"]),
        }

    def _alpaca_frames(self, symbols: list[str], ctx: str) -> dict[str, pd.DataFrame]:
        if self._alpaca is None:
            return {}
        frames = self._alpaca.daily_frames(symbols)
        self._stats[ctx]["alpaca_symbols"] += len(frames)
        self._stats[ctx]["alpaca_missing"] += len([s for s in symbols if s not in frames])
        return frames

    # -------------------------------------------------------------------
    # Metrics from a yfinance-shaped frame (shared by both sources)
    # -------------------------------------------------------------------
    @staticmethod
    def _volume_ratio_from_frame(symbol: str, data: Optional[pd.DataFrame]) -> dict:
        result = {"symbol": symbol, "vol_20d": None, "vol_60d": None, "vol_ratio": None}
        if data is None or data.empty or "Volume" not in data.columns:
            return result
        volume = data["Volume"].dropna()
        if len(volume) < 20:
            return result
        vol_20d = float(volume.tail(20).mean())
        vol_60d = float(volume.tail(60).mean()) if len(volume) >= 60 else float(volume.mean())
        result["vol_20d"] = vol_20d
        result["vol_60d"] = vol_60d
        result["vol_ratio"] = vol_20d / vol_60d if vol_60d > 0 else None
        return result

    def _stock_metrics_from_frame(self, symbol: str, data: Optional[pd.DataFrame]) -> dict:
        entry = {
            "symbol": symbol,
            "rsi_14": None,
            "dist_from_52w_high": None,
            "dist_from_52w_low": None,
            "pe_ratio": None,
        }
        if data is None or data.empty:
            return entry
        close = data["Close"].dropna()
        if len(close) < 2:
            return entry
        entry["rsi_14"] = self._calculate_rsi(close, period=14)
        distances = self._calculate_52w_distances(
            close, data["High"].dropna(), data["Low"].dropna()
        )
        entry.update(distances)
        entry["pe_ratio"] = self._get_pe_ratio(symbol)
        return entry

    # -------------------------------------------------------------------
    # yfinance-based methods (original implementations)
    # -------------------------------------------------------------------
    def _get_etf_volume_ratio_yfinance(self, symbol: str) -> dict:
        """Get 20-day / 60-day average volume ratio via yfinance."""
        if not HAS_YFINANCE:
            print("WARNING: yfinance not installed.", file=sys.stderr)
            return self._volume_ratio_from_frame(symbol, None)
        try:
            return self._volume_ratio_from_frame(symbol, self._get_cached(symbol, period="6mo"))
        except Exception as e:
            print(f"WARNING: Volume ratio failed for {symbol}: {e}", file=sys.stderr)
            return self._volume_ratio_from_frame(symbol, None)

    def _batch_stock_metrics_yfinance(self, symbols: list[str]) -> list[dict]:
        """Batch-download stock data and compute metrics via yfinance."""
        if not HAS_YFINANCE:
            print("WARNING: yfinance not installed.", file=sys.stderr)
            return [
                {
                    "symbol": s,
                    "rsi_14": None,
                    "dist_from_52w_high": None,
                    "dist_from_52w_low": None,
                    "pe_ratio": None,
                }
                for s in symbols
            ]

        try:
            kwargs = {
                "group_by": "ticker",
                "threads": True,
                "progress": False,
            }
            if self._as_of_date is None:
                kwargs["period"] = "1y"
            else:
                kwargs["start"] = (self._as_of_date - timedelta(days=370)).isoformat()
                kwargs["end"] = (self._as_of_date + timedelta(days=1)).isoformat()
            data = yf.download(symbols, **kwargs)
            if self._as_of_date is not None:
                data = _frame_on_or_before(data, self._as_of_date)
        except Exception as e:
            print(f"WARNING: Batch download failed: {e}", file=sys.stderr)
            return [
                {
                    "symbol": s,
                    "rsi_14": None,
                    "dist_from_52w_high": None,
                    "dist_from_52w_low": None,
                    "pe_ratio": None,
                }
                for s in symbols
            ]

        results = []
        for symbol in symbols:
            entry = {
                "symbol": symbol,
                "rsi_14": None,
                "dist_from_52w_high": None,
                "dist_from_52w_low": None,
                "pe_ratio": None,
            }
            try:
                if len(symbols) == 1:
                    sym_data = _flatten_single_ticker(data)
                else:
                    sym_data = data[symbol]

                if sym_data is None or sym_data.empty:
                    results.append(entry)
                    continue

                close = sym_data["Close"].dropna()
                high = sym_data["High"].dropna()
                low = sym_data["Low"].dropna()

                if len(close) < 2:
                    results.append(entry)
                    continue

                entry["rsi_14"] = self._calculate_rsi(close, period=14)

                distances = self._calculate_52w_distances(close, high, low)
                entry["dist_from_52w_high"] = distances["dist_from_52w_high"]
                entry["dist_from_52w_low"] = distances["dist_from_52w_low"]

                entry["pe_ratio"] = self._get_pe_ratio(symbol)

            except Exception as e:
                print(f"WARNING: Metrics failed for {symbol}: {e}", file=sys.stderr)

            results.append(entry)

        return results

    # -------------------------------------------------------------------
    # Public methods (Alpaca -> yfinance symbol-level fallback)
    # -------------------------------------------------------------------
    def get_etf_volume_ratio(self, symbol: str) -> dict:
        """Get 20-day / 60-day average volume ratio for one ETF.

        Returns:
            Dict with keys: symbol, vol_20d, vol_60d, vol_ratio (None if unavailable).
        """
        return self.batch_etf_volume_ratios([symbol])[symbol]

    def batch_etf_volume_ratios(self, symbols: list[str]) -> dict[str, dict]:
        """Batch ETF volume ratios: Alpaca first, yfinance for missing symbols."""
        if not symbols:
            return {}

        frames = self._alpaca_frames(symbols, "etf")
        result: dict[str, dict] = {}
        missing = []
        for sym in symbols:
            entry = self._volume_ratio_from_frame(sym, frames.get(sym))
            if entry["vol_20d"] is not None:
                result[sym] = entry
            else:
                missing.append(sym)

        if missing:
            if self._alpaca is not None:
                self._stats["etf"]["yf_fallbacks"] += 1
            for sym in missing:
                self._stats["etf"]["yf_calls"] += 1
                result[sym] = self._get_etf_volume_ratio_yfinance(sym)
        return {s: result[s] for s in symbols}

    def batch_stock_metrics(self, symbols: list[str]) -> list[dict]:
        """Batch stock metrics: Alpaca bars first, yfinance for missing symbols.

        Returns:
            List of dicts with keys: symbol, rsi_14, dist_from_52w_high,
            dist_from_52w_low, pe_ratio. Values are None if unavailable.
        """
        if not symbols:
            return []

        frames = self._alpaca_frames(symbols, "stock")
        by_symbol: dict[str, dict] = {}
        missing = []
        for sym in symbols:
            entry = self._stock_metrics_from_frame(sym, frames.get(sym))
            if entry["rsi_14"] is not None:
                by_symbol[sym] = entry
            else:
                missing.append(sym)

        if missing:
            if self._alpaca is not None:
                self._stats["stock"]["yf_fallbacks"] += 1
            self._stats["stock"]["yf_calls"] += 1
            for m in self._batch_stock_metrics_yfinance(missing):
                by_symbol[m["symbol"]] = m
        return [by_symbol[s] for s in symbols]

    # -------------------------------------------------------------------
    # Shared utilities (unchanged)
    # -------------------------------------------------------------------
    @staticmethod
    def _calculate_rsi(prices: pd.Series, period: int = 14) -> Optional[float]:
        """Calculate RSI using Wilder's smoothing method."""
        if prices is None or len(prices) < period + 1:
            return None

        deltas = prices.diff()

        gains = deltas.where(deltas > 0, 0.0)
        losses = (-deltas).where(deltas < 0, 0.0)

        first_avg_gain = gains.iloc[1 : period + 1].mean()
        first_avg_loss = losses.iloc[1 : period + 1].mean()

        avg_gain = first_avg_gain
        avg_loss = first_avg_loss

        for i in range(period + 1, len(prices)):
            avg_gain = (avg_gain * (period - 1) + gains.iloc[i]) / period
            avg_loss = (avg_loss * (period - 1) + losses.iloc[i]) / period

        if avg_loss == 0:
            return 100.0

        rs = avg_gain / avg_loss
        rsi = 100.0 - (100.0 / (1.0 + rs))
        return round(rsi, 2)

    @staticmethod
    def _calculate_52w_distances(close: pd.Series, high: pd.Series, low: pd.Series) -> dict:
        """Calculate distance from 52-week high and low."""
        result = {"dist_from_52w_high": None, "dist_from_52w_low": None}

        if close.empty:
            return result

        current = float(close.iloc[-1])
        if current <= 0:
            return result

        high_52w = float(high.max())
        low_52w = float(low.min())

        if high_52w > 0:
            result["dist_from_52w_high"] = round((high_52w - current) / high_52w, 4)

        if low_52w >= 0:
            result["dist_from_52w_low"] = (
                round((current - low_52w) / current, 4) if current > 0 else None
            )

        return result

    def _get_pe_ratio(self, symbol: str) -> Optional[float]:
        """Get trailing P/E ratio for a symbol via yfinance info."""
        try:
            ticker = yf.Ticker(symbol)
            info = ticker.info
            pe = info.get("trailingPE")
            if pe is not None:
                return round(float(pe), 2)
        except Exception:
            pass
        return None

    def _get_cached(self, symbol: str, period: str = "6mo") -> Optional[pd.DataFrame]:
        """Get cached download or fetch new data."""
        cache_key = f"{symbol}_{period}_{self._as_of_date or 'live'}"
        if cache_key in self._cache:
            return self._cache[cache_key]

        try:
            if self._as_of_date is None:
                data = yf.download(symbol, period=period, progress=False)
            else:
                lookback_days = 190 if period == "6mo" else 370
                data = yf.download(
                    symbol,
                    start=(self._as_of_date - timedelta(days=lookback_days)).isoformat(),
                    end=(self._as_of_date + timedelta(days=1)).isoformat(),
                    progress=False,
                )
            data = _flatten_single_ticker(data)
            if self._as_of_date is not None:
                data = _frame_on_or_before(data, self._as_of_date)
            self._cache[cache_key] = data
            return data
        except Exception as e:
            print(f"WARNING: Download failed for {symbol}: {e}", file=sys.stderr)
            return None
