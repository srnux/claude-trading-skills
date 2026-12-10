"""FMP /stable migration for theme-detector.

Keys issued after 2025-08-31 lose v3 access (403). The ETF scanner no
longer uses FMP (Alpaca + yfinance, see test_alpaca_bars.py); what is left:
- ETF holdings: /api/v3/etf-holder/{sym} -> /stable/etf/holdings?symbol=
  (+ v3 fallback); both expose `asset` and `marketValue`.
"""

from unittest.mock import MagicMock, patch

import representative_stock_selector as rss


class TestEtfHoldings:
    def _resp(self, status, payload):
        r = MagicMock()
        r.status_code = status
        r.json.return_value = payload
        return r

    def test_stable_etf_holdings_first(self):
        sel = rss.RepresentativeStockSelector(fmp_api_key="k")
        sel._rate_limit = lambda: None
        with patch.object(rss, "requests") as mock_requests:
            mock_requests.get.return_value = self._resp(
                200, [{"asset": "NVDA", "marketValue": 1_000_000_000}]
            )
            holds = sel._fetch_etf_holdings("SPY", limit=5)
        assert holds[0]["symbol"] == "NVDA"
        assert mock_requests.get.call_args[0][0].endswith("/stable/etf/holdings")
        assert mock_requests.get.call_args[1]["params"] == {"symbol": "SPY"}

    def test_falls_back_to_v3_etf_holder(self):
        sel = rss.RepresentativeStockSelector(fmp_api_key="k")
        sel._rate_limit = lambda: None

        def fake_get(url, params=None, headers=None, timeout=None):
            if "/stable/etf/holdings" in url:
                return self._resp(403, {})
            return self._resp(200, [{"asset": "AAPL", "marketValue": 5}])

        with patch.object(rss, "requests") as mock_requests:
            mock_requests.get.side_effect = fake_get
            holds = sel._fetch_etf_holdings("XLK", limit=5)
        assert holds[0]["symbol"] == "AAPL"
        urls = [c[0][0] for c in mock_requests.get.call_args_list]
        assert any(u.endswith("/api/v3/etf-holder/XLK") for u in urls)
