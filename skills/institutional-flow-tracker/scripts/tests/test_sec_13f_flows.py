"""Tests for the SEC 13F big-investor flow report (synthetic ZIPs, no network)."""

import json
import zipfile
from datetime import date
from pathlib import Path
from unittest.mock import MagicMock

import pytest
import requests
from sec_13f_flows import (
    CusipMapper,
    DataSet,
    Filing,
    build_report,
    classify_direction,
    compute_stock_flows,
    cusip_flow,
    existing_report,
    find_data_sets,
    is_complete,
    main,
    read_filings,
    render_markdown,
    select_filings,
    split_factor,
    split_outliers,
    summarize,
)

Q1, Q2 = date(2026, 3, 31), date(2026, 6, 30)

SUB_HEADER = ["ACCESSION_NUMBER", "FILING_DATE", "SUBMISSIONTYPE", "CIK", "PERIODOFREPORT"]
COVER_HEADER = ["ACCESSION_NUMBER", "ISAMENDMENT", "AMENDMENTTYPE"]
SUMMARY_HEADER = ["ACCESSION_NUMBER", "TABLEENTRYTOTAL"]
INFO_HEADER = [
    "ACCESSION_NUMBER",
    "INFOTABLE_SK",
    "NAMEOFISSUER",
    "TITLEOFCLASS",
    "CUSIP",
    "FIGI",
    "VALUE",
    "SSHPRNAMT",
    "SSHPRNAMTTYPE",
    "PUTCALL",
    "INVESTMENTDISCRETION",
]
AAPL, MSFT, XOM, SPLITCO = "037833100", "594918104", "30231G102", "111111111"


def _tsv(header: list, rows: list) -> str:
    return "\t".join(header) + "\n" + "".join("\t".join(r) + "\n" for r in rows)


def _zip(path: Path, submissions: list, cover: list, info: list, declared: dict | None = None):
    counts: dict = {}
    for r in info:
        counts[r[0]] = counts.get(r[0], 0) + 1
    counts.update(declared or {})
    with zipfile.ZipFile(path, "w") as zf:
        zf.writestr("SUBMISSION.tsv", _tsv(SUB_HEADER, submissions))
        zf.writestr("COVERPAGE.tsv", _tsv(COVER_HEADER, cover))
        zf.writestr(
            "SUMMARYPAGE.tsv", _tsv(SUMMARY_HEADER, [[a, str(n)] for a, n in counts.items()])
        )
        zf.writestr("INFOTABLE.tsv", _tsv(INFO_HEADER, info))
    return path


def _row(acc, cusip, value, shares, kind="SH", putcall=""):
    return [acc, "1", "X", "COM", cusip, "", str(value), str(shares), kind, putcall, "SOLE"]


@pytest.fixture
def data_dir(tmp_path):
    d = tmp_path / "sec-13f"
    d.mkdir()
    # Older window: Q1 holdings. A, B complete; C only files Q1; E's original is
    # incomplete in the data set (declares 50 rows, has 1) and gets no restatement.
    _zip(
        d / "01mar2026-31may2026_form13f.zip",
        [
            ["A-1", "15-MAY-2026", "13F-HR", "000A", "31-MAR-2026"],
            ["B-1", "14-MAY-2026", "13F-HR", "000B", "31-MAR-2026"],
            ["C-1", "14-MAY-2026", "13F-HR", "000C", "31-MAR-2026"],
            ["E-1", "14-MAY-2026", "13F-HR", "000E", "31-MAR-2026"],
            ["N-1", "15-MAY-2026", "13F-NT", "000N", "31-MAR-2026"],
        ],
        [["A-1", "N", ""], ["B-1", "N", ""], ["C-1", "N", ""], ["E-1", "N", ""]],
        [
            _row("A-1", AAPL, 100_000, 1_000),  # $100
            _row("B-1", AAPL, 100_000, 1_000),
            _row("A-1", XOM, 50_000, 1_000),  # $50
            _row("A-1", SPLITCO, 200_000, 1_000),  # $200, splits 2:1 in Q2
            _row("B-1", SPLITCO, 200_000, 1_000),
            _row("C-1", MSFT, 999_999, 9_999),  # C did not file Q2 -> ignored
            _row("E-1", AAPL, 1, 1),  # incomplete filing -> E ignored
            _row("A-1", AAPL, 5_000, 50, putcall="CALL"),  # option -> ignored
        ],
        declared={"E-1": 50},
    )
    # Newer window: Q2 holdings. B restates its Q2 report (restatement replaces
    # the original); B's typing error row for XOM (dollars in the share column)
    # must be dropped.
    _zip(
        d / "01jun2026-31aug2026_form13f.zip",
        [
            ["A-2", "14-AUG-2026", "13F-HR", "000A", "30-JUN-2026"],
            ["B-2", "13-AUG-2026", "13F-HR", "000B", "30-JUN-2026"],
            ["B-2R", "20-AUG-2026", "13F-HR/A", "000B", "30-JUN-2026"],
            ["D-2", "13-AUG-2026", "13F-HR", "000D", "30-JUN-2026"],
            ["E-2", "13-AUG-2026", "13F-HR", "000E", "30-JUN-2026"],
        ],
        [
            ["A-2", "N", ""],
            ["B-2", "N", ""],
            ["B-2R", "Y", "RESTATEMENT"],
            ["D-2", "N", ""],
            ["E-2", "N", ""],
        ],
        [
            _row("A-2", AAPL, 132_000, 1_200),  # $110, +200 shares
            _row("B-2", AAPL, 1, 1),  # replaced by the restatement
            _row("B-2R", AAPL, 110_000, 1_000),
            _row("B-2R", XOM, 40_000, 40_000_000),  # $0.001 per share: typing error
            _row("A-2", XOM, 40_000, 800),  # $50, -200 shares
            _row("A-2", SPLITCO, 210_000, 2_000),  # $105 after a 2:1 split
            _row("B-2R", SPLITCO, 210_000, 2_000),
            _row("D-2", MSFT, 999_999, 9_999),  # D only filed Q2 -> ignored
            _row("E-2", AAPL, 999_999, 9_999),  # E incomplete in Q1 -> ignored
            _row("A-2", XOM, 1_000, 10, kind="PRN"),  # bond -> ignored
        ],
    )
    return d


MEMBERS = {
    "AAPL": {"name": "Apple Inc.", "sector": "Information Technology"},
    "MSFT": {"name": "Microsoft", "sector": "Information Technology"},
    "XOM": {"name": "ExxonMobil", "sector": "Energy"},
    "SPLT": {"name": "Split Co", "sector": "Industrials"},
}
TICKERS = {AAPL: "AAPL", MSFT: "MSFT", XOM: "XOM", SPLITCO: "SPLT"}


class FakeMapper:
    def __init__(self, mapping):
        self.cache = dict(mapping)

    def map(self, cusips):
        return {c: self.cache.get(c) for c in cusips}


def _report(data_dir):
    return build_report(
        find_data_sets(data_dir),
        mapper=FakeMapper(TICKERS),
        members=MEMBERS,
        today=date(2026, 12, 8),
        log=lambda _msg: None,
    )


# --- discovery and filings ---------------------------------------------------


def test_find_data_sets_orders_by_window(data_dir):
    (data_dir / "notes.zip").write_text("x")
    sets = find_data_sets(data_dir)
    assert [s.window_end for s in sets] == [date(2026, 5, 31), date(2026, 8, 31)]


def test_read_filings_keeps_originals_and_restatements_only(data_dir):
    newer = {f.accession: f for f in read_filings(data_dir / "01jun2026-31aug2026_form13f.zip")}
    assert set(newer) == {"A-2", "B-2", "B-2R", "D-2", "E-2"}
    assert newer["B-2R"].restatement is True
    older = read_filings(data_dir / "01mar2026-31may2026_form13f.zip")
    assert "N-1" not in {f.accession for f in older}
    assert {f.accession: f.declared_entries for f in older}["E-1"] == 50


def test_new_holdings_amendment_is_dropped(tmp_path):
    path = _zip(
        tmp_path / "01jun2026-31aug2026_form13f.zip",
        [["X-A", "20-AUG-2026", "13F-HR/A", "000X", "30-JUN-2026"]],
        [["X-A", "Y", "NEW HOLDINGS"]],
        [_row("X-A", AAPL, 1, 1)],
    )
    assert read_filings(path) == []


@pytest.mark.parametrize(
    "rows,declared,expected", [(95, 100, True), (94, 100, False), (1, None, True), (0, None, False)]
)
def test_is_complete(rows, declared, expected):
    filing = Filing("a", "1", Q1, Q1, declared)
    assert is_complete(filing, rows) is expected


def test_select_filings_prefers_restatement_and_skips_incomplete():
    filings = [
        Filing("q1", "1", Q1, date(2026, 5, 1), 10),
        Filing("orig", "1", Q2, date(2026, 8, 10), 10),
        Filing("restated", "1", Q2, date(2026, 8, 10), 10, restatement=True),
        Filing("q1-two", "2", Q1, date(2026, 5, 1), 10),
        Filing("q2-two-broken", "2", Q2, date(2026, 8, 1), 10),
    ]
    rows = {"q1": 10, "orig": 10, "restated": 10, "q1-two": 10, "q2-two-broken": 1}
    assert select_filings(filings, (Q1, Q2), rows) == {"q1": Q1, "restated": Q2}


# --- flows ---------------------------------------------------------------------


@pytest.mark.parametrize(
    "share_ratio,price_ratio,expected",
    [
        (2.0, 1.9, 2.0),  # 2:1 split
        (25.0, 24.0, 25.0),  # 25:1 split (any ratio, not a fixed list)
        (0.1, 0.105, 0.1),  # 1:10 reverse split
        (1.1, 0.9, 1.0),  # ordinary buying
        (2.0, 1.0, 1.0),  # doubled holdings without a price drop is buying
        (None, 2.0, 1.0),
    ],
)
def test_split_factor(share_ratio, price_ratio, expected):
    assert split_factor(share_ratio, price_ratio) == pytest.approx(expected)


def test_cusip_flow_drops_holders_with_impossible_price():
    prev = {"a": [1000.0, 100_000.0], "b": [1000.0, 100_000.0], "c": [1000.0, 100_000.0]}
    curr = {
        "a": [1100.0, 110_000.0],
        "b": [1000.0, 100_000.0],
        "c": [4_000_000.0, 100_000.0],  # dollars in the share column
    }
    flow = cusip_flow(prev, curr)
    assert flow["excluded_rows"] == 1
    # a +100 shares; b flat; c dropped in both quarters
    assert flow["flow_usd"] == pytest.approx(100 * 100)
    assert flow["base_value_usd"] == pytest.approx(2000 * 100)


def test_cusip_flow_counts_new_and_closed_positions():
    prev = {"a": [1000.0, 100_000.0], "old": [500.0, 50_000.0]}
    curr = {"a": [1000.0, 100_000.0], "new": [300.0, 30_000.0]}
    flow = cusip_flow(prev, curr)
    assert flow["flow_usd"] == pytest.approx((300 - 500) * 100)


def test_compute_stock_flows_combines_cusips_of_one_ticker():
    old, new = "OLDCUSIP1", "NEWCUSIP1"
    positions = {
        (Q1, old): {"a": [1000.0, 100_000.0]},
        (Q2, new): {"a": [1050.0, 105_000.0]},
    }
    flows = compute_stock_flows(positions, (Q1, Q2), {old: "AAPL", new: "AAPL"}, MEMBERS)
    assert len(flows) == 1
    assert flows[0]["flow_pct"] == pytest.approx(5.0)
    assert flows[0]["sector"] == "Technology"


def test_compute_stock_flows_skips_non_members_and_unmapped():
    positions = {(Q1, AAPL): {"a": [1.0, 1.0]}, (Q2, AAPL): {"a": [1.0, 1.0]}}
    assert compute_stock_flows(positions, (Q1, Q2), {AAPL: None}, MEMBERS) == []
    assert compute_stock_flows(positions, (Q1, Q2), {AAPL: "ZZZZ"}, MEMBERS) == []


def test_split_outliers():
    flows = [{"flow_pct": 3.0}, {"flow_pct": -60.0}, {"flow_pct": 900.0}]
    counted, outliers = split_outliers(flows)
    assert counted == [{"flow_pct": 3.0}]
    assert len(outliers) == 2


def test_summarize_weights_by_value():
    flows = [
        {"sector": "Technology", "flow_usd": 30.0, "base_value_usd": 1000.0},
        {"sector": "Energy", "flow_usd": -10.0, "base_value_usd": 1000.0},
    ]
    summary = summarize(flows)
    assert summary["net_flow_pct"] == pytest.approx(1.0)
    assert summary["sector_flows"] == {"Energy": -1.0, "Technology": 3.0}


@pytest.mark.parametrize(
    "pct,direction",
    [
        (2.0, "strong_buying"),
        (0.5, "buying"),
        (0.32, "neutral"),  # Q4 2025 -> Q1 2026: within normal quarter-to-quarter noise
        (0.0, "neutral"),
        (-0.32, "neutral"),
        (-0.5, "selling"),
        (-2.0, "strong_selling"),
    ],
)
def test_classify_direction(pct, direction):
    assert classify_direction(pct) == direction


# --- end to end ----------------------------------------------------------------


def test_build_report_end_to_end(data_dir):
    report = _report(data_dir)
    assert report["quarter_prev"] == "2026-03-31"
    assert report["quarter_curr"] == "2026-06-30"
    assert report["managers_compared"] == 2  # A and B; C, D one quarter only; E incomplete
    assert report["incomplete_filings_skipped"] == 1  # E-1 (B-2 is complete, just superseded)
    assert report["stocks_covered"] == 3  # AAPL, XOM, SPLT
    assert report["splits_adjusted"] == [{"ticker": "SPLT", "factor": 2.0}]
    assert report["rows_dropped_bad_price"] == 1  # B's XOM typing error
    # AAPL +200 sh x $110 = +22,000 on base 2,000 x 110 = 220,000
    # XOM (A only) -200 sh x $50 = -10,000 on base 1,000 x 50 = 50,000
    # SPLT flat on base 2,000 x 105 = 210,000 -> net 12,000 / 480,000 = 2.5%
    assert report["net_flow_pct"] == pytest.approx(2.5, abs=1e-3)
    assert report["flow_direction"] == "strong_buying"
    assert report["sector_flows"]["Technology"] == pytest.approx(10.0)
    assert report["sector_flows"]["Energy"] == pytest.approx(-20.0)
    assert report["data_age_days"] == (date(2026, 12, 8) - Q2).days
    markdown = render_markdown(report)
    assert "SPLT (2:1)" in markdown
    assert "1 holdings with an impossible price dropped" in markdown


def test_build_report_needs_two_zips():
    with pytest.raises(ValueError):
        build_report([], mapper=FakeMapper({}), members=MEMBERS, log=lambda _m: None)


# --- CUSIP mapping ---------------------------------------------------------------


class TestCusipMapper:
    def _resp(self, payload, status=200, headers=None):
        resp = MagicMock()
        resp.status_code = status
        resp.json.return_value = payload
        resp.headers = headers or {}
        return resp

    def test_batches_of_ten_and_caches(self, tmp_path):
        calls = []

        def post(url, json, timeout):
            calls.append(json)
            return self._resp([{"data": [{"ticker": "T" + j["idValue"][-2:]}]} for j in json])

        cusips = [f"0000000{i:02d}" for i in range(23)]
        mapper = CusipMapper(tmp_path / "map.json", post=post, sleep=lambda _s: None)
        result = mapper.map(cusips)

        assert [len(c) for c in calls] == [10, 10, 3]
        assert result["000000007"] == "T07"
        again = CusipMapper(tmp_path / "map.json", post=post, sleep=lambda _s: None)
        again.map(cusips)
        assert len(calls) == 3  # served from the disk cache

    def test_unknown_cusip_cached_as_none_and_share_class_ticker(self, tmp_path):
        def post(url, json, timeout):
            return self._resp(
                [{"warning": "No identifier found."}, {"data": [{"ticker": "BRK/B"}]}]
            )

        mapper = CusipMapper(tmp_path / "map.json", post=post, sleep=lambda _s: None)
        assert mapper.map(["AAAAAAAAA", "084670702"]) == {"AAAAAAAAA": None, "084670702": "BRK.B"}
        assert json.loads((tmp_path / "map.json").read_text())["AAAAAAAAA"] is None

    def test_service_down_leaves_cusips_unmapped_for_next_run(self, tmp_path):
        def post(url, json, timeout):
            raise requests.ConnectionError("down")

        mapper = CusipMapper(tmp_path / "map.json", post=post, sleep=lambda _s: None)
        assert mapper.map(["AAAAAAAAA"]) == {"AAAAAAAAA": None}
        assert "AAAAAAAAA" not in mapper.cache

    def test_rate_limit_waits_and_retries(self, tmp_path):
        responses = [
            self._resp([], status=429, headers={"ratelimit-reset": "7"}),
            self._resp([{"data": [{"ticker": "AAPL"}]}]),
        ]
        waits = []
        mapper = CusipMapper(
            tmp_path / "map.json", post=lambda *a, **k: responses.pop(0), sleep=waits.append
        )
        assert mapper.map([AAPL]) == {AAPL: "AAPL"}
        assert waits == [7.0]


# --- CLI ------------------------------------------------------------------------


def test_main_reuses_existing_report(data_dir, tmp_path, capsys):
    out = tmp_path / "reports"
    out.mkdir()
    names = [s.path.name for s in find_data_sets(data_dir)]
    (out / "institutional_13f_flows_2026Q2.json").write_text(json.dumps({"zip_files": names}))

    assert (
        existing_report(out, find_data_sets(data_dir)).name == "institutional_13f_flows_2026Q2.json"
    )
    assert main(["--data-dir", str(data_dir), "--output-dir", str(out)]) == 0
    assert "Up to date" in capsys.readouterr().out


def test_main_without_zips_fails_with_download_hint(tmp_path, capsys):
    assert main(["--data-dir", str(tmp_path), "--output-dir", str(tmp_path / "r")]) == 1
    assert "sec.gov" in capsys.readouterr().err


def test_dataset_is_hashable():
    assert DataSet(Path("x"), Q1, Q2) == DataSet(Path("x"), Q1, Q2)


def test_pick_pair_until_selects_earlier_windows(tmp_path):
    from sec_13f_flows import pick_pair

    for name in (
        "01sep2025-30nov2025_form13f.zip",
        "01dec2025-28feb2026_form13f.zip",
        "01mar2026-31may2026_form13f.zip",
        "01jun2026-31aug2026_form13f.zip",
    ):
        (tmp_path / name).write_bytes(b"")
    sets = find_data_sets(tmp_path)

    assert [s.path.name[:9] for s in pick_pair(sets)] == ["01mar2026", "01jun2026"]
    until = pick_pair(sets, until=date(2026, 2, 28))
    assert [s.path.name[:9] for s in until] == ["01sep2025", "01dec2025"]
    assert pick_pair(sets, until=date(2025, 12, 1)) == []


def test_main_until_reports_older_pair(data_dir, tmp_path, capsys):
    out = tmp_path / "reports"
    assert (
        main(["--data-dir", str(data_dir), "--output-dir", str(out), "--until", "2026-05-31"]) == 1
    )
    assert "two SEC 13F ZIPs" in capsys.readouterr().err
