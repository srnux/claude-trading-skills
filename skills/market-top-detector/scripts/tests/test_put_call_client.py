"""Tests for the Cboe daily put/call ratio auto-fetch."""

from datetime import date
from unittest.mock import MagicMock, patch

import requests
from put_call_client import fetch_equity_put_call


def _json_response(payload, status_code=200):
    resp = MagicMock()
    resp.status_code = status_code
    resp.json.return_value = payload
    if status_code >= 400:
        resp.raise_for_status.side_effect = requests.HTTPError(f"{status_code}")
    else:
        resp.raise_for_status = MagicMock()
    return resp


def _payload(equity="0.60"):
    return {
        "ratios": [
            {"name": "TOTAL PUT/CALL RATIO", "value": "0.92"},
            {"name": "INDEX PUT/CALL RATIO", "value": "1.03"},
            {"name": "EQUITY PUT/CALL RATIO", "value": equity},
        ]
    }


def _url_date(call):
    url = call.args[0]
    return url.rsplit("/", 1)[1].split("_", 1)[0]


class TestFetchEquityPutCall:
    @patch("put_call_client.requests.get")
    def test_returns_equity_ratio_for_as_of_date(self, mock_get):
        mock_get.return_value = _json_response(_payload("0.60"))

        result = fetch_equity_put_call(as_of_date=date(2026, 12, 7))

        assert result["value"] == 0.60
        assert result["date"] == "2026-12-07"
        assert result["is_fresh"] is True
        assert result["days_old"] == 0
        assert "Cboe" in result["source"]
        assert _url_date(mock_get.call_args_list[0]) == "2026-12-07"

    @patch("put_call_client.requests.get")
    def test_steps_back_when_today_not_published(self, mock_get):
        mock_get.side_effect = [
            _json_response({}, status_code=403),
            _json_response(_payload("0.71")),
        ]

        result = fetch_equity_put_call(as_of_date=date(2026, 12, 8))

        assert result["value"] == 0.71
        assert result["date"] == "2026-12-07"
        assert result["days_old"] == 1

    @patch("put_call_client.requests.get")
    def test_skips_weekends(self, mock_get):
        mock_get.return_value = _json_response(_payload())

        result = fetch_equity_put_call(as_of_date=date(2026, 12, 6))  # Sunday

        assert _url_date(mock_get.call_args_list[0]) == "2026-12-04"  # Friday
        assert result["date"] == "2026-12-04"

    @patch("put_call_client.requests.get")
    def test_gives_up_after_lookback(self, mock_get):
        mock_get.return_value = _json_response({}, status_code=403)

        result = fetch_equity_put_call(as_of_date=date(2026, 12, 8), max_lookback_days=3)

        assert result is None
        assert mock_get.call_count == 3

    @patch("put_call_client.requests.get")
    def test_network_error_returns_none(self, mock_get):
        mock_get.side_effect = requests.ConnectionError("down")

        assert fetch_equity_put_call(as_of_date=date(2026, 12, 8)) is None

    @patch("put_call_client.requests.get")
    def test_missing_equity_entry_tries_previous_day(self, mock_get):
        mock_get.side_effect = [
            _json_response({"ratios": [{"name": "TOTAL PUT/CALL RATIO", "value": "0.9"}]}),
            _json_response(_payload("0.65")),
        ]

        result = fetch_equity_put_call(as_of_date=date(2026, 12, 8))

        assert result["value"] == 0.65
        assert result["date"] == "2026-12-07"

    @patch("put_call_client.requests.get")
    def test_out_of_range_value_is_rejected(self, mock_get):
        mock_get.return_value = _json_response(_payload("7.5"))

        assert fetch_equity_put_call(as_of_date=date(2026, 12, 8), max_lookback_days=1) is None

    @patch("put_call_client.requests.get")
    def test_non_numeric_value_is_rejected(self, mock_get):
        mock_get.return_value = _json_response(_payload("n/a"))

        assert fetch_equity_put_call(as_of_date=date(2026, 12, 8), max_lookback_days=1) is None
