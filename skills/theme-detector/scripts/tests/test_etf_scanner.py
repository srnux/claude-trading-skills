"""Unit tests for ETFScanner FMP API migration.

Tests FMP backend, symbol normalization, caching, batching,
per-symbol retry, symbol-level fallback, and backend stats.
"""

from datetime import date
from unittest.mock import patch

import numpy as np
import pandas as pd
from etf_scanner import ETFScanner, _frame_on_or_before


def test_dataframe_ceiling_handles_timezone_naive_aware_and_invalid_indexes():
    frame = pd.DataFrame(
        {"Close": [1.0, 2.0, 3.0, 4.0]},
        index=[
            "2026-04-06",
            pd.Timestamp("2026-04-06 23:30", tz="America/New_York"),
            "2026-04-07",
            "not-a-date",
        ],
    )

    filtered = _frame_on_or_before(frame, date(2026, 4, 6))

    assert filtered["Close"].tolist() == [1.0, 2.0]


def test_dataframe_ceiling_rejects_nat_numeric_and_all_future_rows():
    frame = pd.DataFrame(
        {"Close": [1.0, 2.0, 3.0]},
        index=[pd.NaT, 0, "2026-04-07"],
    )

    assert _frame_on_or_before(frame, date(2026, 4, 6)).empty


@patch("etf_scanner.yf")
def test_yfinance_batch_filters_provider_overfetch_before_metrics(mock_yf):
    scanner = ETFScanner(as_of_date=date(2026, 4, 6))
    mock_yf.download.return_value = pd.DataFrame(
        {
            "Close": list(range(1, 18)) + [1_000.0],
            "High": list(range(1, 18)) + [1_001.0],
            "Low": list(range(1, 18)) + [999.0],
        },
        index=pd.date_range("2026-03-21", periods=18, freq="D"),
    )
    mock_yf.Ticker.return_value.info = {}

    [result] = scanner._batch_stock_metrics_yfinance(["AAPL"])

    assert result["dist_from_52w_high"] == 0.0


@patch("etf_scanner.yf")
def test_yfinance_cache_filters_before_storing(mock_yf):
    scanner = ETFScanner(as_of_date=date(2026, 4, 6))
    mock_yf.download.return_value = pd.DataFrame(
        {"Close": [100.0, 999.0]},
        index=pd.to_datetime(["2026-04-06", "2026-04-07"]),
    )

    data = scanner._get_cached("AAPL")

    assert data is not None
    assert data["Close"].tolist() == [100.0]
    assert scanner._cache["AAPL_6mo_2026-04-06"].equals(data)


def _multiindex_frame(symbol, fields, first_level="Price", periods=60):
    """yfinance >= 0.2.48 single-ticker shape: columns like ('Volume', 'GLD')."""
    index = pd.date_range("2026-01-01", periods=periods, freq="D")
    values = {
        "Close": np.linspace(100, 160, periods),
        "High": np.linspace(101, 161, periods),
        "Low": np.linspace(99, 159, periods),
        "Volume": [1_000_000.0] * (periods - 20) + [2_000_000.0] * 20,
    }
    if first_level == "Price":
        tuples = [(f, symbol) for f in fields]
        names = ["Price", "Ticker"]
    else:  # group_by="ticker"
        tuples = [(symbol, f) for f in fields]
        names = ["Ticker", "Price"]
    columns = pd.MultiIndex.from_tuples(tuples, names=names)
    return pd.DataFrame({c: values[f] for c, f in zip(tuples, fields)}, index=index).set_axis(
        columns, axis=1
    )


@patch("etf_scanner.yf")
def test_yfinance_volume_ratio_handles_multiindex_columns(mock_yf, capsys):
    """yfinance 1.x returns ('Volume', 'GLD') columns for one ticker; the ratio
    must still be a number, not a 'Series' float() error."""
    scanner = ETFScanner()
    mock_yf.download.return_value = _multiindex_frame("GLD", ["Close", "Volume"])

    result = scanner._get_etf_volume_ratio_yfinance("GLD")

    assert "Volume ratio failed" not in capsys.readouterr().err
    assert result["vol_20d"] == 2_000_000.0
    assert result["vol_ratio"] is not None
    assert round(result["vol_ratio"], 4) == round(2_000_000.0 / (4_000_000.0 / 3), 4)


@patch("etf_scanner.yf")
def test_yfinance_single_symbol_batch_handles_ticker_first_multiindex(mock_yf, capsys):
    """group_by='ticker' with one symbol returns ('AAPL', 'Close') columns."""
    scanner = ETFScanner()
    mock_yf.download.return_value = _multiindex_frame(
        "AAPL", ["Close", "High", "Low"], first_level="Ticker"
    )
    mock_yf.Ticker.return_value.info = {}

    [result] = scanner._batch_stock_metrics_yfinance(["AAPL"])

    assert "Metrics failed" not in capsys.readouterr().err
    assert result["rsi_14"] is not None
    assert result["dist_from_52w_high"] is not None


# ---------------------------------------------------------------------------
# TestCalculateRSI
# ---------------------------------------------------------------------------
class TestCalculateRSI:
    """Tests for the static _calculate_rsi method."""

    def test_known_sequence_rsi(self):
        """RSI of a known oscillating sequence returns a value in (0, 100)."""
        # 20 data points with alternating gains and losses
        prices = pd.Series(
            [
                44.0,
                44.34,
                44.09,
                44.15,
                43.61,
                44.33,
                44.83,
                45.10,
                45.42,
                45.84,
                46.08,
                45.89,
                46.03,
                45.61,
                46.28,
                46.28,
                46.00,
                46.03,
                46.41,
                46.22,
            ]
        )
        rsi = ETFScanner._calculate_rsi(prices, period=14)
        assert rsi is not None
        assert 0 < rsi < 100

    def test_insufficient_data_returns_none(self):
        """Fewer than period+1 data points returns None."""
        prices = pd.Series([10.0, 11.0, 12.0])
        assert ETFScanner._calculate_rsi(prices, period=14) is None

    def test_all_gains_returns_100(self):
        """Monotonically increasing prices produce RSI = 100."""
        prices = pd.Series([float(i) for i in range(1, 20)])
        rsi = ETFScanner._calculate_rsi(prices, period=14)
        assert rsi == 100.0


# ---------------------------------------------------------------------------
# TestCalculate52wDistances
# ---------------------------------------------------------------------------
class TestCalculate52wDistances:
    """Tests for the static _calculate_52w_distances method."""

    def test_at_52w_high_returns_zero(self):
        """When current price equals 52w high, dist_from_52w_high is 0."""
        close = pd.Series([90.0, 95.0, 100.0])
        high = pd.Series([92.0, 97.0, 100.0])
        low = pd.Series([88.0, 93.0, 98.0])
        result = ETFScanner._calculate_52w_distances(close, high, low)
        assert result["dist_from_52w_high"] == 0.0

    def test_at_52w_low_returns_zero(self):
        """When current price equals 52w low, dist_from_52w_low is 0."""
        close = pd.Series([100.0, 95.0, 88.0])
        high = pd.Series([102.0, 97.0, 90.0])
        low = pd.Series([98.0, 93.0, 88.0])
        result = ETFScanner._calculate_52w_distances(close, high, low)
        assert result["dist_from_52w_low"] == 0.0

    def test_midpoint_values(self):
        """Midpoint values produce non-zero distances for both."""
        close = pd.Series([50.0, 100.0, 75.0])
        high = pd.Series([52.0, 102.0, 77.0])
        low = pd.Series([48.0, 98.0, 73.0])
        result = ETFScanner._calculate_52w_distances(close, high, low)
        assert result["dist_from_52w_high"] is not None
        assert result["dist_from_52w_low"] is not None
        assert result["dist_from_52w_high"] > 0
        assert result["dist_from_52w_low"] > 0
