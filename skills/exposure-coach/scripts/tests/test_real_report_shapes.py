"""Exposure-coach must understand the reports the upstream skills really write.

sector-analyst (analyze_sector_rotation.py --json), theme-detector and the SEC
13F flow report each have their own shape; these tests pin the translation.
"""

import json
import subprocess
import sys
from pathlib import Path

import pytest
from calculate_exposure import (
    determine_bias,
    determine_participation,
    extract_institutional_score,
    extract_sector_score,
    extract_theme_score,
    normalize_sector_input,
    normalize_theme_input,
)

SECTOR_REPORT = {
    "meta": {"date": "2026-12-08", "freshness": {"date": "2026-12-07", "is_fresh": True}},
    "groups": {"score": 52, "regime": "balanced"},
    "cycle_phase": {"phase": "mid"},
    "ranking": [
        {"rank": 1, "sector": "Healthcare", "ratio": 0.35},
        {"rank": 2, "sector": "Technology", "ratio": 0.27},
        {"rank": 3, "sector": "Communication Services", "ratio": 0.26},
        {"rank": 4, "sector": "Utilities", "ratio": 0.04},
    ],
}

THEME_REPORT = {
    "report_type": "theme_detector",
    "summary": {"bullish_count": 2, "bearish_count": 1},
    "themes": {
        "all": [
            {"name": "AI", "direction": "bullish", "heat": 80.0},
            {"name": "Health", "direction": "bullish", "heat": 40.0},
            {"name": "Uranium", "direction": "bearish", "heat": 60.0},
        ]
    },
}


class TestSectorShape:
    def test_score_comes_from_risk_regime_score(self):
        assert extract_sector_score(normalize_sector_input(SECTOR_REPORT)) == 52

    def test_leadership_is_top_ranked_sector_in_coach_vocabulary(self):
        assert normalize_sector_input(SECTOR_REPORT)["leadership"] == "healthcare"

    @pytest.mark.parametrize(
        "name,expected",
        [
            ("Technology", "technology"),
            ("Communication Services", "communications"),
            ("Consumer Cyclical", "consumer discretionary"),
            ("Consumer Defensive", "staples"),
            ("Financial", "financials"),
            ("Basic Materials", "materials"),
            ("Energy", "energy"),
            ("Industrials", "industrials"),
            ("Utilities", "utilities"),
        ],
    )
    def test_sector_name_mapping(self, name, expected):
        report = dict(SECTOR_REPORT, ranking=[{"rank": 1, "sector": name, "ratio": 0.3}])
        assert normalize_sector_input(report)["leadership"] == expected

    def test_dispersion_is_spread_of_uptrend_ratios(self):
        dispersion = normalize_sector_input(SECTOR_REPORT)["dispersion"]
        # population spread of 0.35, 0.27, 0.26, 0.04
        assert dispersion == pytest.approx(0.1151, abs=1e-3)

    def test_feeds_bias_and_participation(self):
        normalized = normalize_sector_input(SECTOR_REPORT)
        assert determine_bias("transitional", None, normalized, None) == "DEFENSIVE"
        assert determine_participation(60, 60, normalized) == "BROAD"

    def test_legacy_shape_passes_through_unchanged(self):
        legacy = {"sector_score": 70, "leadership": "Technology", "dispersion": 0.05}
        assert normalize_sector_input(legacy) == legacy

    def test_none_passes_through(self):
        assert normalize_sector_input(None) is None

    def test_empty_ranking_gives_score_only(self):
        normalized = normalize_sector_input(dict(SECTOR_REPORT, ranking=[]))
        assert normalized["sector_score"] == 52
        assert "leadership" not in normalized
        assert "dispersion" not in normalized


class TestThemeShape:
    def test_score_is_heat_balance_of_bullish_vs_bearish_themes(self):
        # bullish heat 120, bearish heat 60 -> 50 + 50 * 60 / 180 = 66.7 -> 67
        assert extract_theme_score(normalize_theme_input(THEME_REPORT)) == 67

    def test_all_bearish_gives_zero(self):
        report = {"themes": {"all": [{"direction": "bearish", "heat": 50.0}]}}
        assert extract_theme_score(normalize_theme_input(report)) == 0

    def test_no_heat_is_neutral(self):
        report = {"themes": {"all": []}}
        assert extract_theme_score(normalize_theme_input(report)) == 50

    def test_missing_heat_values_are_skipped(self):
        report = {
            "themes": {
                "all": [
                    {"direction": "bullish", "heat": None},
                    {"direction": "bullish", "heat": 30.0},
                ]
            }
        }
        assert extract_theme_score(normalize_theme_input(report)) == 100

    def test_legacy_shape_passes_through_unchanged(self):
        legacy = {"theme_score": 70}
        assert normalize_theme_input(legacy) == legacy


class TestInstitutional13fShape:
    def test_flow_direction_is_scored(self):
        report = {"flow_direction": "buying", "net_flow_pct": 0.8, "sector_flows": {}}
        assert extract_institutional_score(report) == 70

    def test_sector_flows_drive_bias(self):
        report = {
            "flow_direction": "neutral",
            "sector_flows": {"Technology": 1.5, "Consumer Discretionary": 0.5, "Energy": -0.5},
        }
        assert determine_bias("transitional", None, None, report) == "GROWTH"


def test_cli_counts_real_sector_and_theme_reports(tmp_path: Path):
    sector = tmp_path / "sector.json"
    theme = tmp_path / "theme.json"
    sector.write_text(json.dumps(SECTOR_REPORT))
    theme.write_text(json.dumps(THEME_REPORT))
    script = Path(__file__).resolve().parents[1] / "calculate_exposure.py"

    proc = subprocess.run(
        [
            sys.executable,
            str(script),
            "--sector",
            str(sector),
            "--theme",
            str(theme),
            "--output-dir",
            str(tmp_path),
            "--json-only",
        ],
        capture_output=True,
        text=True,
        timeout=120,
    )

    assert proc.returncode == 0, proc.stderr
    report = json.loads(next(tmp_path.glob("exposure_posture_*.json")).read_text())
    assert "sector" in report["inputs_provided"]
    assert "theme" in report["inputs_provided"]
