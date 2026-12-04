"""Tests for scripts/riskstats/indicators.py (port of TradingAgents indicators.ts)."""

import importlib.util
import json
import math
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
SOURCE = REPO_ROOT / "scripts" / "riskstats" / "indicators.py"
FIXTURES = REPO_ROOT / "scripts" / "tests" / "fixtures" / "tradingagents"


def _load():
    spec = importlib.util.spec_from_file_location("indicators_under_test", SOURCE)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)
    return mod


ind = _load()
BARS = json.loads((FIXTURES / "LH_1y.json").read_text(encoding="utf-8"))
EXPECTED = json.loads((FIXTURES / "LH_expected.json").read_text(encoding="utf-8"))["indicators"]
FROM = "2026-10-01"
D, H, L, C = BARS["dates"], BARS["highs"], BARS["lows"], BARS["closes"]


def _columns():
    mac = ind.macd(C, 12, 26, 9)
    bb = ind.bollinger(C, 20, 2)
    a = ind.adx(H, L, C, 14)
    st = ind.stochastic(H, L, C, 14, 3)
    return {
        "sma_20": ind.sma(C, 20),
        "sma_50": ind.sma(C, 50),
        "ema_20": ind.ema(C, 20),
        "rsi_14": ind.rsi(C, 14),
        "macd_12_26_9": mac[0],
        "macd_signal_12_26_9": mac[1],
        "macd_histogram_12_26_9": mac[2],
        "bb_upper_20": bb[0],
        "bb_middle_20": bb[1],
        "bb_lower_20": bb[2],
        "bb_percent_b_20": bb[3],
        "bb_bandwidth_20": bb[4],
        "atr_14": ind.atr(H, L, C, 14),
        "adx_14": a[0],
        "plus_di_14": a[1],
        "minus_di_14": a[2],
        "stoch_k_14_3": st[0],
        "stoch_d_14_3": st[1],
        "roc_20": ind.roc(C, 20),
    }


def _same(got, want, tol=1e-9):
    assert len(got) == len(want)
    for i, (g, w) in enumerate(zip(got, want)):
        if w is None:
            assert g is None, i
        else:
            assert g is not None and abs(g - w) <= tol, (i, g, w)


def test_parity_with_tradingagents_lh():
    cols = _columns()
    assert set(cols) == set(EXPECTED["columns"])
    for name, want in EXPECTED["columns"].items():
        _same(cols[name], want)
    lines = {}
    crossing_kinds = {}
    for res in EXPECTED["results"]:
        for line in res["lines"]:
            lines[line["column"]] = line
        for cr in res["crossings"]:
            crossing_kinds[cr["kind"]] = cr
    for name, line in lines.items():
        if line["facts"] is None:
            continue
        got = ind.facts(D, cols[name], FROM)
        f = line["facts"]
        assert abs(got["start"] - f["start"]["value"]) <= 1e-9
        assert abs(got["end"] - f["end"]["value"]) <= 1e-9
        assert abs(got["change"] - f["change"]) <= 1e-9
        assert abs(got["min"] - f["min"]["value"]) <= 1e-9
        assert abs(got["max"] - f["max"]["value"]) <= 1e-9
        assert got["min_date"] == f["min"]["date"] and got["max_date"] == f["max"]["date"]
        if f["slope"] is None:
            assert got["slope"] is None
        else:
            assert abs(got["slope"] - f["slope"]) <= 1e-9
    pairs = {
        "close vs SMA 20": (C, cols["sma_20"]),
        "close vs SMA 50": (C, cols["sma_50"]),
        "SMA 20 vs SMA 50": (cols["sma_20"], cols["sma_50"]),
        "close vs EMA 20": (C, cols["ema_20"]),
        "RSI vs 70": (cols["rsi_14"], 70),
        "RSI vs 30": (cols["rsi_14"], 30),
        "MACD vs signal": (cols["macd_12_26_9"], cols["macd_signal_12_26_9"]),
        "MACD vs zero": (cols["macd_12_26_9"], 0),
        "close vs upper band": (C, cols["bb_upper_20"]),
        "close vs lower band": (C, cols["bb_lower_20"]),
        "ADX vs 25": (cols["adx_14"], 25),
    }
    assert set(pairs) == set(crossing_kinds)
    for kind, (a, b) in pairs.items():
        got = ind.crossings(D, a, b, FROM)
        want = crossing_kinds[kind]
        assert got["since"] == want["since"], kind
        assert got["side"] == want["side"], kind
        # event wording differs per kind; compare dates and recompute direction from the sides
        assert [e[0] for e in got["events"]] == [e["date"] for e in want["events"]], kind
        assert [e[1] for e in got["events"]] == [e[1] for e in _directions(kind, want)], kind


def _directions(kind, want):
    above_words = {"above", "into above 70", "back above 30", "outside above"}
    inverted = {"close vs upper band": {"outside above": "above", "back inside": "below"}}
    out = []
    for e in want["events"]:
        word = e["event"]
        if kind in inverted:
            d = inverted[kind][word]
        elif kind == "close vs lower band":
            d = "above" if word == "back inside" else "below"
        else:
            d = "above" if word in above_words else "below"
        out.append((e["date"], d))
    return out


def test_warmup_is_none():
    c = [float(x) for x in range(1, 61)]
    assert ind.sma(c, 5)[:4] == [None] * 4 and ind.sma(c, 5)[4] is not None
    assert ind.ema(c, 5)[:4] == [None] * 4 and ind.ema(c, 5)[4] is not None
    assert ind.roc(c, 20)[:20] == [None] * 20 and ind.roc(c, 20)[20] is not None
    line, sig, hist = ind.macd(c, 12, 26, 9)
    assert line[:25] == [None] * 25 and line[25] is not None
    assert sig[:33] == [None] * 33 and sig[33] is not None
    assert hist[:33] == [None] * 33
    for series in ind.bollinger(c, 20, 2):
        assert len(series) == 60
    assert ind.bollinger(c, 20, 2)[1][:19] == [None] * 19


def test_rsi_first_value_at_index_n():
    c = [10, 11, 10.5, 11.5, 12, 11, 12.5, 13, 12, 13.5, 14, 13, 14.5, 15, 14, 15.5]
    out = ind.rsi(c, 5)
    assert out[:5] == [None] * 5 and out[5] is not None
    gains = sum(max(c[i] - c[i - 1], 0) for i in range(1, 6))
    losses = sum(max(c[i - 1] - c[i], 0) for i in range(1, 6))
    assert math.isclose(out[5], 100 * gains / (gains + losses))
    assert ind.rsi([1, 2, 3], 5) == [None, None, None]


def test_ema_seeded_with_sma():
    c = [2.0, 4.0, 6.0, 8.0, 10.0, 7.0]
    out = ind.ema(c, 4)
    assert out[:3] == [None] * 3
    assert math.isclose(out[3], 5.0)
    assert math.isclose(out[4], 5.0 + (10.0 - 5.0) * 2 / 5)
    assert math.isclose(out[5], out[4] + (7.0 - out[4]) * 2 / 5)


def test_bollinger_population_sd():
    c = [1.0, 2.0, 3.0, 4.0, 5.0]
    upper, middle, lower, pct_b, bw = ind.bollinger(c, 5, 2)
    sd = math.sqrt(2.0)  # population sd of 1..5 (sample sd would be sqrt(2.5))
    assert math.isclose(middle[4], 3.0)
    assert math.isclose(upper[4], 3.0 + 2 * sd)
    assert math.isclose(lower[4], 3.0 - 2 * sd)
    assert math.isclose(pct_b[4], (5.0 - lower[4]) / (4 * sd))
    assert math.isclose(bw[4], 4 * sd / 3.0 * 100)


def test_adx_first_value_at_2n_minus_1():
    n = 5
    h = [10 + i * 0.5 + (i % 3) * 0.3 for i in range(30)]
    low = [x - 1.0 - (i % 2) * 0.2 for i, x in enumerate(h)]
    c = [x - 0.4 for x in h]
    a, plus, minus = ind.adx(h, low, c, n)
    assert a[: 2 * n - 1] == [None] * (2 * n - 1) and a[2 * n - 1] is not None
    assert plus[:n] == [None] * n and plus[n] is not None
    assert minus[n] is not None


def test_crossing_skips_equal_values():
    dates = ["d1", "d2", "d3", "d4", "d5", "d6"]
    a = [1, 3, 2, 2, 1, 3]
    b = [2, 2, 2, 2, 2, 2]
    out = ind.crossings(dates, a, b, "d1")
    # d1 below, d2 above (cross), d3 and d4 equal (skipped), d5 below (cross), d6 above (cross)
    assert out["events"] == [("d6", "above"), ("d5", "below"), ("d2", "above")]
    assert out["since"] == "d1" and out["side"] == "above"
    # equal values never flip the side on their own
    assert ind.crossings(dates[:4], [1, 3, 2, 2], b[:4], "d1")["events"] == [("d2", "above")]
    # from_date hides earlier events
    assert ind.crossings(dates, a, b, "d5")["events"] == [("d6", "above"), ("d5", "below")]
    # missing values are skipped
    assert ind.crossings(dates[:3], [None, 3, 1], [2, 2, 2], "d1")["events"] == [("d3", "below")]


def test_facts_basic():
    dates = ["a", "b", "c", "d"]
    f = ind.facts(dates, [None, 1.0, 3.0, 2.0], "a")
    assert (f["start"], f["end"], f["change"]) == (1.0, 2.0, 1.0)
    assert (f["min"], f["min_date"], f["max"], f["max_date"]) == (1.0, "b", 3.0, "c")
    assert math.isclose(f["slope"], 0.5)
    assert ind.facts(dates, [None, None, None, 5.0], "a")["slope"] is None
    assert ind.facts(dates, [None] * 4, "a") is None


def test_none_inputs_raise_value_error():
    import pytest

    c = [1.0, 2.0, None, 4.0, 5.0, 6.0]
    h = [2.0, 3.0, 4.0, 5.0, 6.0, 7.0]
    lo = [0.5, 1.0, None, 3.0, 4.0, 5.0]
    ok = [1.0, 2.0, 3.0, 4.0, 5.0, 6.0]
    for fn in (
        lambda: ind.sma(c, 3),
        lambda: ind.ema(c, 3),
        lambda: ind.rsi(c, 3),
        lambda: ind.macd(c, 2, 3, 2),
        lambda: ind.bollinger(c, 3),
        lambda: ind.roc(c, 2),
        lambda: ind.stochastic(h, ok, c, 3, 2),
    ):
        with pytest.raises(ValueError, match="index 2"):
            fn()
    for name, fn in (("atr", ind.atr), ("adx", ind.adx)):
        with pytest.raises(ValueError, match=name + ".*low.*index 2"):
            fn(h, lo, ok, 2)
    with pytest.raises(ValueError, match="stochastic.*high.*index 0"):
        ind.stochastic([None] + h[1:], ok, ok, 3, 2)
