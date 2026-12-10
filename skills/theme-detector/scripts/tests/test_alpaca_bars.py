"""Alpaca daily bars for the theme detector: sip only, batched, yfinance-shaped."""

from datetime import date
from unittest.mock import MagicMock, patch

import numpy as np
import pandas as pd
import pytest
from alpaca_bars import AlpacaBars
from etf_scanner import ETFScanner


def _resp(status, payload=None, text=""):
    r = MagicMock()
    r.status_code = status
    r.json.return_value = payload
    r.text = text
    return r


def _bar(day, close, volume=1_000_000):
    return {
        "t": f"2026-{day}T05:00:00Z",
        "o": close,
        "h": close + 1,
        "l": close - 1,
        "c": close,
        "v": volume,
    }


def _bars(n, start_close=100.0, last20_volume=2_000_000):
    days = pd.bdate_range("2026-01-02", periods=n)
    out = []
    for i, d in enumerate(days):
        vol = last20_volume if i >= n - 20 else 1_000_000
        out.append(
            {
                "t": f"{d.date().isoformat()}T05:00:00Z",
                "o": start_close + i,
                "h": start_close + i + 1,
                "l": start_close + i - 1,
                "c": start_close + i,
                "v": vol,
            }
        )
    return out


class TestFromEnv:
    def test_none_without_keys(self, monkeypatch):
        monkeypatch.delenv("ALPACA_API_KEY", raising=False)
        monkeypatch.delenv("ALPACA_SECRET_KEY", raising=False)
        monkeypatch.delenv("MARKET_DATA_SOURCE", raising=False)
        assert AlpacaBars.from_env() is None

    def test_none_when_market_data_source_fmp(self, monkeypatch):
        monkeypatch.setenv("ALPACA_API_KEY", "k")
        monkeypatch.setenv("ALPACA_SECRET_KEY", "s")
        monkeypatch.setenv("MARKET_DATA_SOURCE", "fmp")
        assert AlpacaBars.from_env() is None

    def test_enabled_with_keys(self, monkeypatch):
        monkeypatch.setenv("ALPACA_API_KEY", "k")
        monkeypatch.setenv("ALPACA_SECRET_KEY", "s")
        monkeypatch.delenv("MARKET_DATA_SOURCE", raising=False)
        assert isinstance(AlpacaBars.from_env(), AlpacaBars)


class TestFetch:
    def test_pages_merge_into_oldest_first_frames(self):
        client = AlpacaBars("k", "s")
        pages = [
            _resp(
                200,
                {
                    "bars": {"GLD": [_bar("12-08", 350.0)], "BRK.B": [_bar("12-08", 500.0)]},
                    "next_page_token": "p2",
                },
            ),
            _resp(200, {"bars": {"GLD": [_bar("12-09", 352.7, 13_756_390)]}}),
        ]
        client._http_get = MagicMock(side_effect=pages)

        frames = client.daily_frames(["GLD", "BRK-B", "NOPE"])

        assert set(frames) == {"GLD", "BRK-B"}
        gld = frames["GLD"]
        assert list(gld.columns) == ["Open", "High", "Low", "Close", "Volume"]
        assert gld["Close"].tolist() == [350.0, 352.7]
        assert gld["Volume"].iloc[-1] == 13_756_390
        assert gld.index.is_monotonic_increasing
        first_params = client._http_get.call_args_list[0].args[1]
        assert first_params["feed"] == "sip"
        assert first_params["symbols"] == "GLD,BRK.B,NOPE"
        assert client._http_get.call_args_list[1].args[1]["page_token"] == "p2"
        assert client.calls_made == 2

    def test_403_does_not_retry_on_iex(self, capsys):
        """iex volume is one exchange's share (~3%): a volume ratio must never
        silently switch to it. A refused sip request means no Alpaca data."""
        client = AlpacaBars("k", "s")
        client._http_get = MagicMock(return_value=_resp(403, text="subscription"))

        assert client.daily_frames(["GLD"]) == {}
        assert client._http_get.call_count == 1
        assert "sip" in capsys.readouterr().err

    def test_network_error_returns_empty(self):
        client = AlpacaBars("k", "s")
        client._http_get = MagicMock(side_effect=ConnectionError("down"))
        assert client.daily_frames(["GLD"]) == {}

    def test_chunks_of_100_symbols(self):
        client = AlpacaBars("k", "s")
        client._http_get = MagicMock(return_value=_resp(200, {"bars": {}}))
        letters = "ABCDEFGHIJKLMNO"
        symbols = [f"X{a}{b}" for a in letters for b in letters][:150]
        client.daily_frames(symbols)
        assert client._http_get.call_count == 2

    def test_skips_non_us_symbols(self):
        client = AlpacaBars("k", "s")
        client._http_get = MagicMock(return_value=_resp(200, {"bars": {}}))
        client.daily_frames(["RHM.DE", "^GSPC"])
        client._http_get.assert_not_called()

    def test_as_of_sets_end_and_drops_later_rows(self):
        client = AlpacaBars("k", "s", as_of_date=date(2026, 12, 8))
        client._http_get = MagicMock(
            return_value=_resp(200, {"bars": {"GLD": [_bar("12-08", 350.0), _bar("12-09", 9.0)]}})
        )
        frames = client.daily_frames(["GLD"])
        assert frames["GLD"]["Close"].tolist() == [350.0]
        assert client._http_get.call_args.args[1]["end"] == "2026-12-09T00:00:00+00:00"

    def test_live_end_is_older_than_15_minutes(self):
        """Free plans refuse sip data newer than 15 minutes (403 'recent SIP
        data'), which hits every live run once pre-market trading starts."""
        from datetime import datetime, timedelta, timezone

        client = AlpacaBars("k", "s")
        client._http_get = MagicMock(return_value=_resp(200, {"bars": {}}))
        before = datetime.now(timezone.utc)
        client.daily_frames(["GLD"])
        end = datetime.fromisoformat(client._http_get.call_args.args[1]["end"])
        assert before - timedelta(minutes=17) <= end <= before - timedelta(minutes=15)

    def test_as_of_today_still_caps_end_before_now(self):
        """theme_detector always passes today's date; end must not become
        tomorrow, or the free plan refuses the whole request."""
        from datetime import datetime, timedelta, timezone

        client = AlpacaBars("k", "s", as_of_date=datetime.now(timezone.utc).date())
        client._http_get = MagicMock(return_value=_resp(200, {"bars": {}}))
        before = datetime.now(timezone.utc)
        client.daily_frames(["GLD"])
        end = datetime.fromisoformat(client._http_get.call_args.args[1]["end"])
        assert end <= before - timedelta(minutes=15)

    def test_cache_avoids_second_request(self):
        client = AlpacaBars("k", "s")
        client._http_get = MagicMock(
            return_value=_resp(200, {"bars": {"GLD": [_bar("12-08", 350.0)]}})
        )
        client.daily_frames(["GLD"])
        client.daily_frames(["GLD"])
        assert client._http_get.call_count == 1


def _client_with(bars_by_symbol):
    client = AlpacaBars("k", "s")
    client._http_get = MagicMock(return_value=_resp(200, {"bars": bars_by_symbol}))
    return client


class TestScannerUsesAlpaca:
    @patch("etf_scanner.yf")
    def test_etf_volume_ratio_from_alpaca_without_yfinance(self, mock_yf):
        scanner = ETFScanner(alpaca=_client_with({"GLD": _bars(80)}))

        result = scanner.batch_etf_volume_ratios(["GLD"])

        assert result["GLD"]["vol_20d"] == 2_000_000.0
        assert result["GLD"]["vol_ratio"] == pytest.approx(2_000_000.0 / (80_000_000 / 60))
        mock_yf.download.assert_not_called()
        stats = scanner.backend_stats()
        assert stats["etf"]["alpaca_symbols"] == 1
        assert stats["etf"]["yf_calls"] == 0

    @patch("etf_scanner.yf")
    def test_symbol_missing_from_alpaca_falls_back_to_yfinance(self, mock_yf):
        scanner = ETFScanner(alpaca=_client_with({"GLD": _bars(80)}))
        mock_yf.download.return_value = pd.DataFrame({"Volume": [5.0] * 30, "Close": [1.0] * 30})

        result = scanner.batch_etf_volume_ratios(["GLD", "NOPE"])

        assert result["NOPE"]["vol_20d"] == 5.0
        stats = scanner.backend_stats()
        assert stats["etf"]["alpaca_missing"] == 1
        assert stats["etf"]["yf_calls"] == 1
        assert stats["etf"]["yf_fallbacks"] == 1

    @patch("etf_scanner.yf")
    def test_stock_metrics_from_alpaca_pe_from_yfinance(self, mock_yf):
        scanner = ETFScanner(alpaca=_client_with({"NVDA": _bars(260)}))
        mock_yf.Ticker.return_value.info = {"trailingPE": 42.5}

        [m] = scanner.batch_stock_metrics(["NVDA"])

        assert m["rsi_14"] == 100.0
        assert m["dist_from_52w_high"] == pytest.approx(1 / (100 + 259 + 1), abs=1e-4)
        assert m["dist_from_52w_low"] is not None
        assert m["pe_ratio"] == 42.5
        mock_yf.download.assert_not_called()

    @patch("etf_scanner.yf")
    def test_without_alpaca_uses_yfinance_only(self, mock_yf):
        scanner = ETFScanner()
        mock_yf.download.return_value = pd.DataFrame(
            {"Volume": np.full(30, 7.0), "Close": np.ones(30)}
        )
        result = scanner.batch_etf_volume_ratios(["GLD"])
        assert result["GLD"]["vol_20d"] == 7.0
        assert scanner.backend_stats()["etf"]["alpaca_symbols"] == 0
