"""Tests for E5 news relevance. No network: every source is a fake."""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
sys.path.insert(
    0, str(Path(__file__).resolve().parents[2] / "skills" / "swing-candidate-metrics" / "scripts")
)

from scripts.evals._sources import CallBudget, Sources  # noqa: E402
from scripts.evals.e5_news import (  # noqa: E402
    COLLISION_TICKERS,
    TauricError,
    is_relevant,
    judge_sheet,
    precision,
    run_e5,
)

CFG = {"limit": 8, "threshold_precision": 0.9, "seed": 1}


def art(title, url="https://example.com/x"):
    return {"article": {"id": "a", "title": title, "publisher": "p", "url": url}}


def test_on_word_is_not_onsemi():
    names = ["onsemi", "ON Semiconductor"]
    assert is_relevant(art("Stocks move on Fed news"), names) is False
    assert is_relevant(art("onsemi raises guidance"), names) is True


def test_att_literal():
    assert is_relevant(art("AT&T beats estimates"), ["AT&T"]) is True
    assert is_relevant(art("Batting average"), ["AT&T"]) is False


def test_url_slug_counts():
    a = art("Quarterly results", "https://x.com/2026/10/labcorp-lh-q3/")
    assert is_relevant(a, ["Labcorp"]) is True


def test_precision_k():
    arts = [art("Labcorp news")] * 6 + [art("other")] * 2
    assert precision(arts, ["Labcorp"], 8) == 0.75
    assert precision([], ["Labcorp"], 8) is None


class FakeTauric:
    """name_for: ticker -> profile name; news: query -> list of titles."""

    def __init__(self, budget, names, news, fail=None):
        self.budget, self.names, self.news, self.fail = budget, names, news, fail
        self.queries = []

    def profile(self, sym):
        self.budget.spend()
        return {"instrument": {"name": self.names[sym]}} if sym in self.names else None

    def news_search(self, q, limit=8):
        self.budget.spend()
        self.queries.append(q)
        if self.fail:
            raise TauricError(self.fail, "stop")
        return [art(t) for t in self.news.get(q, [])]


def _tickers(n):
    return {f"T{i}": [f"Name{i}"] for i in range(n)}


def _news(n, sym_good=True):
    news = {}
    for i in range(n):
        news[f"Name{i}"] = [f"Name{i} jumps"] * 8
        news[f"T{i}"] = [f"Name{i} jumps"] * 8 if sym_good else ["random"] * 8
    return news


def test_collision_rule():
    tickers = {"F": ["Ford"], "LH": ["Labcorp"]}
    news = {
        "Ford": ["Ford sales", "other", "other", "other"],
        "F": ["Ford sales"] * 4,
        "Labcorp": ["Labcorp"] * 4,
        "LH": ["Labcorp"] * 4,
    }
    budget = CallBudget(100)
    s = Sources(tauric=FakeTauric(budget, {}, news))
    res = run_e5(s, tickers, CFG, budget)
    v = next(x for x in res["verdicts"] if "collision" in x["name"].lower())
    assert v["pass"] is False
    assert "F" in v["reason"]
    assert "LH" not in v["reason"]
    assert set(COLLISION_TICKERS) >= {"F", "LH"}


def test_full_run_passes_with_enough_tickers():
    budget = CallBudget(1000)
    s = Sources(tauric=FakeTauric(budget, {}, _news(30)))
    res = run_e5(s, _tickers(30), CFG, budget)
    assert res["not_checked"] == []
    name_v = next(v for v in res["verdicts"] if "name" in v["name"].lower())
    assert name_v["pass"] is True


def test_too_few_scored():
    budget = CallBudget(100)
    s = Sources(tauric=FakeTauric(budget, {}, _news(5)))
    res = run_e5(s, _tickers(5), CFG, budget)
    assert all(v["pass"] is not True for v in res["verdicts"][:1])
    assert "too few" in res["verdicts"][0]["reason"]


def test_no_tauric_not_configured():
    res = run_e5(Sources(tauric=None), _tickers(3), CFG, CallBudget(10))
    assert all(v["pass"] is None for v in res["verdicts"])
    assert any("not configured" in v["reason"] for v in res["verdicts"])
    assert "tauric" in res["not_configured"]
    assert len(res["not_checked"]) == 3


def test_budget_stop_no_verdict_passes():
    budget = CallBudget(3 * 30)  # 30 tickers need 90 calls; 100 tickers asked
    s = Sources(tauric=FakeTauric(budget, {}, _news(100)))
    res = run_e5(s, _tickers(100), CFG, budget)
    assert all(v["pass"] is None for v in res["verdicts"])
    assert all("incomplete coverage" in v["reason"] for v in res["verdicts"])
    assert len(res["not_checked"]) == len(set(res["not_checked"]))
    done = len(res["results"])
    assert len(res["not_checked"]) == 100 - done
    assert 0 < done < 100


def test_quota_stop_no_verdict_passes():
    budget = CallBudget(1000)
    s = Sources(tauric=FakeTauric(budget, {}, _news(40), fail="quota"))
    res = run_e5(s, _tickers(40), CFG, budget)
    assert all(v["pass"] is None for v in res["verdicts"])
    assert len(res["not_checked"]) == 40
    assert len(set(res["not_checked"])) == 40


def test_profile_name_used_and_symbol_call_only_for_ticker():
    budget = CallBudget(100)
    tauric = FakeTauric(budget, {"LH": "LABCORP HOLDINGS INC."}, {"LABCORP": ["Labcorp x"]})
    res = run_e5(Sources(tauric=tauric), {"LH": ["Lab Corp of America"]}, CFG, budget)
    assert tauric.queries == ["LABCORP", "LH"]
    assert res["results"]["LH"]["query_name"].lower().startswith("labcorp")


def test_judge_sheet_seeded_share():
    results = {}
    for i in range(40):
        arms = {
            arm: {
                "precision": 0.5,
                "articles": [
                    {"title": f"t{i}{arm}{j}", "url": f"u{j}", "relevant": j % 2 == 0}
                    for j in range(8)
                ],
            }
            for arm in ("name", "symbol")
        }
        results[f"T{i}"] = {"arms": arms}
    a = judge_sheet(results, 0.10, 3)
    b = judge_sheet(results, 0.10, 3)
    assert a == b
    rows = [ln for ln in a.splitlines() if ln.startswith("| T") and "| Arm |" not in ln]
    assert len(rows) == 64
    assert "relevant = the article is about this company, not just a word match" in a
    assert judge_sheet(results, 0.10, 4) != a


def test_citi_not_citizens():
    assert is_relevant(art("Citizens Financial rallies"), ["Citi"]) is False


def test_ford_not_bradford():
    assert is_relevant(art("Bradford Exchange"), ["Ford"]) is False


def test_real_config_collision_aliases_reject_common_words():
    import yaml

    cfg = yaml.safe_load(
        (Path(__file__).resolve().parents[2] / "config/evals/data-source-evals.yaml").read_text(
            encoding="utf-8"
        )
    )["e5"]["tickers"]
    for sym, title in [
        ("ON", "Stocks move on Fed news"),
        ("ALL", "All eyes on CPI"),
        ("KEY", "Key levels to watch"),
    ]:
        assert is_relevant(art(title), cfg[sym]) is False, sym


def test_ticker_only_title_not_relevant():
    assert is_relevant(art("F shares jump"), ["Ford"]) is False


def test_slug_percent_decoded():
    assert is_relevant(art("x", "https://a.com/news/at%26t-earnings"), ["AT&T"]) is True


def test_curly_apostrophe():
    assert is_relevant(art("Lowe\u2019s beats"), ["Lowe's"]) is True
    assert is_relevant(art("x", "https://a.com/lowe\u2019s-q3"), ["Lowe's"]) is True
    assert is_relevant(art("x", "https://a.com/lowe's-q3"), ["Lowe's"]) is True


def test_slug_dot_separates_words():
    assert is_relevant(art("x", "https://a.com/2026/ford.html"), ["Ford"]) is True


def test_judge_sheet_newline_in_title_single_row():
    results = {
        "T0": {
            "arms": {
                "name": {"articles": [{"title": "a\nb\r\nc", "url": "u", "relevant": True}]},
                "symbol": {"articles": []},
            }
        }
    }
    sheet = judge_sheet(results, 1.0, 1)
    rows = [ln for ln in sheet.splitlines() if ln.startswith("| T0")]
    assert len(rows) == 1
    assert "a b c" in rows[0]


# ---- "Tauric refuses or has nothing" counts as a miss (precision 0), not as not-checked --


class RefusingNews(FakeTauric):
    def __init__(self, budget, names, news, refuse):
        super().__init__(budget, names, news)
        self.refuse = refuse  # query -> error kind

    def news_search(self, q, limit=8):
        if q in self.refuse:
            self.budget.spend()
            raise TauricError(self.refuse[q], "no")
        return super().news_search(q, limit=limit)


def test_refused_ticker_query_scores_zero_and_keeps_coverage():
    budget = CallBudget(1000)
    s = Sources(tauric=RefusingNews(budget, {}, _news(30), {"T0": "invalid"}))
    res = run_e5(s, _tickers(30), CFG, budget)
    assert res["not_checked"] == []
    assert res["results"]["T0"]["arms"]["symbol"]["precision"] == 0.0
    assert res["results"]["T0"]["arms"]["symbol"]["missed"] == "tauric: invalid"
    assert res["metrics"]["symbol_scored"] == 30
    name_v = next(v for v in res["verdicts"] if "name" in v["name"].lower())
    assert name_v["pass"] is True


def test_empty_name_result_scores_zero_not_unchecked():
    budget = CallBudget(1000)
    news = _news(30)
    news["Name0"] = []
    s = Sources(tauric=FakeTauric(budget, {}, news))
    res = run_e5(s, _tickers(30), CFG, budget)
    assert res["not_checked"] == []
    assert res["results"]["T0"]["arms"]["name"]["precision"] == 0.0
    assert res["results"]["T0"]["arms"]["name"]["missed"] == "no articles"


def test_temporary_outage_stays_not_checked():
    budget = CallBudget(1000)
    s = Sources(tauric=RefusingNews(budget, {}, _news(30), {"T0": "unavailable"}))
    res = run_e5(s, _tickers(30), CFG, budget)
    assert "T0 (tauric: unavailable)" in res["not_checked"]
