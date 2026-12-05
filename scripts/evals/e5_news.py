"""E5: does searching news by company name beat searching by the bare ticker.

The verdicts decide whether the repo keeps its rule never to search news by a bare ticker. The
only symbol-text news call in the repo lives in ``run_e5`` below, as the comparison arm.
"""

from __future__ import annotations

import random
import re
import sys
from urllib.parse import unquote, urlparse

from scripts.evals._sources import (
    TAURIC_MISS_KINDS,
    VENDOR_DIR,
    BudgetExhausted,
    CallBudget,
    Sources,
)

if str(VENDOR_DIR) not in sys.path:
    sys.path.insert(0, str(VENDOR_DIR))

from _tauric_data import TauricError  # noqa: E402
from catalysts import clean_company_name  # noqa: E402

STOP_KINDS = {"quota", "rate_limited", "not_configured"}
COLLISION_TICKERS = ["LH", "A", "F", "T", "C", "ON", "ALL", "KEY", "LOW", "IT"]
DEFAULT_THRESHOLD = 0.9
DEFAULT_LIMIT = 8
DEFAULT_MIN_SCORED = 30

NAME_OVERALL = "News search by company name is precise enough"
NAME_COLLISION = "Name search beats ticker search on collision tickers"
DECIDES_OVERALL = "the repo keeps its rule: never search news by a bare ticker"
DECIDES_COLLISION = "the repo keeps its rule: never search news by a bare ticker"
RUBRIC = "relevant = the article is about this company, not just a word match"

EXPLANATIONS = {
    "tickers_asked": "How many companies were tested.",
    "tickers_done": "How many got both searches (by name and by ticker) answered.",
    "name_scored": "Companies where the name search returned articles to judge.",
    "symbol_scored": "Companies where the ticker search returned articles to judge.",
    "name_precision": "Average share of name-search articles that are about the company "
    "(0.9 or more is needed).",
    "symbol_precision": "Same for the bare-ticker search (shown for comparison).",
    "collision_tickers_done": "Look-alike tickers (F, T, ON, ...) that were tested.",
    "collision_losses": "Look-alike tickers where the ticker search beat the name search.",
}


# ---- pure helpers ------------------------------------------------------------------------


def _text(article: dict) -> str:
    inner = (article or {}).get("article") or {}
    path = re.sub(r"[-/_.]", " ", unquote(urlparse(str(inner.get("url") or "")).path))
    return f"{inner.get('title') or ''} {path}".replace("\u2019", "'")


def is_relevant(article: dict, names: list[str]) -> bool:
    """Whole-word, case-insensitive match of any name in the title or the URL path."""
    text = _text(article)
    for name in names:
        if not name or not name.strip():
            continue
        wanted = name.strip().replace("\u2019", "'")
        if re.search(rf"(?<!\w){re.escape(wanted)}(?!\w)", text, re.IGNORECASE):
            return True
    return False


def precision(articles: list[dict], names: list[str], k: int) -> float | None:
    if not articles:
        return None
    top = articles[:k]
    return sum(1 for a in top if is_relevant(a, names)) / min(k, len(articles))


def _mean(values: list[float]) -> float | None:
    return sum(values) / len(values) if values else None


def judge_sheet(results: dict, share: float, seed: int) -> str:
    """Markdown sheet with a seeded sample of articles for a human or LLM to judge."""
    rows = []
    for ticker in sorted(results):
        for arm in ("name", "symbol"):
            for art in (results[ticker].get("arms") or {}).get(arm, {}).get("articles") or []:
                rows.append((ticker, arm, art))
    n = min(len(rows), round(len(rows) * share))
    picked = sorted(random.Random(seed).sample(range(len(rows)), n))
    lines = [
        "# E5 judging sheet",
        "",
        f"Rubric: {RUBRIC}.",
        "",
        "Fill the last column with YES (about this company) or NO (just a word match).",
        "",
        "| Ticker | Arm | Title | URL | Automatic verdict | Human/LLM verdict |",
        "|---|---|---|---|---|---|",
    ]
    for i in picked:
        ticker, arm, art = rows[i]
        auto = "relevant" if art.get("relevant") else "not relevant"
        title = " ".join(str(art.get("title") or "").replace("|", "/").split())
        lines.append(f"| {ticker} | {arm} | {title} | {art.get('url') or ''} | {auto} | |")
    return "\n".join(lines) + "\n"


# ---- the run -----------------------------------------------------------------------------


class _Stop(Exception):
    pass


def _search(ask, tauric, query: str, limit: int) -> tuple[list[dict], str | None]:
    """News for one query, plus why Tauric served nothing (a miss), or None when it served some.

    A refusal Tauric gives because it does not have the answer (TAURIC_MISS_KINDS) and an empty
    result both count as a miss. Any other failure propagates and leaves the ticker unchecked.
    """
    try:
        articles = ask(tauric.news_search, query, limit=limit) or []
    except TauricError as exc:
        if exc.kind not in TAURIC_MISS_KINDS:
            raise
        return [], f"tauric: {exc.kind}"
    return articles, (None if articles else "no articles")


def _arm(articles: list[dict], names: list[str], k: int, missed: str | None = None) -> dict:
    if missed:
        return {"precision": 0.0, "missed": missed, "articles": []}
    return {
        "precision": precision(articles, names, k),
        "articles": [
            {
                "title": (a.get("article") or {}).get("title"),
                "url": (a.get("article") or {}).get("url"),
                "relevant": is_relevant(a, names),
            }
            for a in articles[:k]
        ],
    }


def _verdicts(res: dict, th: float, min_scored: int, asked: list[str], tickers: list[str]) -> list:
    """A pass or fail needs every asked ticker processed and enough scored ones."""
    results = res["results"]
    if res["tauric_missing"]:
        reason = (None, "tauric not configured")
        return [
            {"name": NAME_OVERALL, "pass": None, "reason": reason[1], "decides": DECIDES_OVERALL},
            {
                "name": NAME_COLLISION,
                "pass": None,
                "reason": reason[1],
                "decides": DECIDES_COLLISION,
            },
        ]
    incomplete = f"incomplete coverage: {len(results)} of {len(asked)} tickers"
    complete = len(results) == len(asked)
    name_p = [r["arms"]["name"]["precision"] for r in results.values()]
    name_p = [p for p in name_p if p is not None]
    if not complete:
        v1 = (None, incomplete)
    elif len(name_p) < min_scored:
        v1 = (None, f"too few scored: {len(name_p)} of {min_scored} needed")
    else:
        mean = sum(name_p) / len(name_p)
        v1 = (mean >= th, f"name precision {mean:.2f} over {len(name_p)} companies (need {th})")
    coll = [t for t in COLLISION_TICKERS if t in asked]
    if not complete:
        v2 = (None, incomplete)
    elif not coll:
        v2 = (None, "no collision tickers in the sample")
    else:
        unscored = [t for t in coll if results[t]["arms"]["name"]["precision"] is None]
        losses = [
            t
            for t in coll
            if t not in unscored
            and (results[t]["arms"]["symbol"]["precision"] or 0.0)
            > results[t]["arms"]["name"]["precision"]
        ]
        if unscored:
            v2 = (None, f"too few scored: no name articles for {', '.join(unscored)}")
        elif losses:
            v2 = (False, f"ticker search beat name search on {', '.join(losses)}")
        else:
            v2 = (True, f"name search matched or beat ticker search on all {len(coll)}")
    return [
        {"name": NAME_OVERALL, "pass": v1[0], "reason": v1[1], "decides": DECIDES_OVERALL},
        {"name": NAME_COLLISION, "pass": v2[0], "reason": v2[1], "decides": DECIDES_COLLISION},
    ]


def run_e5(
    sources: Sources,
    tickers: dict[str, list[str]],
    cfg: dict,
    budget: CallBudget,
) -> dict:
    limit = cfg.get("limit", DEFAULT_LIMIT)
    th = cfg.get("threshold_precision", DEFAULT_THRESHOLD)
    min_scored = cfg.get("min_scored", DEFAULT_MIN_SCORED)
    tauric = sources.tauric
    notes = list(sources.notes)
    asked = list(tickers)
    results: dict[str, dict] = {}
    not_checked: list[str] = []
    state = {"exhausted": False, "stopped": None}

    def ask(fn, *args, **kw):
        try:
            return fn(*args, **kw)
        except TauricError as exc:
            if exc.kind in STOP_KINDS:
                state["stopped"] = exc.kind
                notes.append(f"tauric: {exc.kind}")
                raise _Stop from None
            raise

    if tauric is not None:
        for sym in asked:
            if state["exhausted"] or state["stopped"]:
                break
            aliases = list(tickers[sym] or [])
            try:
                profile = None
                try:
                    profile = ask(tauric.profile, sym)
                except TauricError as exc:
                    notes.append(f"tauric: {exc.kind} on profile {sym}")
                inst = (profile or {}).get("instrument") or {}
                cleaned = clean_company_name(inst.get("name") or "") if profile else ""
                names = list(dict.fromkeys(n for n in [cleaned, *aliases] if n))
                query_name = cleaned or (aliases[0] if aliases else "")
                if not query_name:
                    not_checked.append(f"{sym} (no company name known)")
                    continue
                by_name, name_missed = _search(ask, tauric, query_name, limit)
                # The one permitted symbol-text news call in the repo: E5's comparison arm sends
                # the bare ticker to measure how much worse it is than the company-name query.
                by_symbol, symbol_missed = _search(ask, tauric, sym, limit)
            except _Stop:
                break
            except BudgetExhausted:
                state["exhausted"] = True
                break
            except TauricError as exc:
                notes.append(f"tauric: {exc.kind} on {sym}")
                not_checked.append(f"{sym} (tauric: {exc.kind})")
                continue
            results[sym] = {
                "names": names,
                "query_name": query_name,
                "arms": {
                    "name": _arm(by_name, names, limit, name_missed),
                    "symbol": _arm(by_symbol, names, limit, symbol_missed),
                },
            }

    if tauric is None:
        why = "tauric not configured"
    elif state["exhausted"]:
        why = "budget exhausted"
        notes.append("budget: call budget reached")
    elif state["stopped"]:
        why = f"tauric {state['stopped']}"
    else:
        why = None
    listed = {n.split(" (")[0] for n in not_checked}
    if why:
        for sym in asked:
            if sym not in results and sym not in listed:
                not_checked.append(f"{sym} ({why})")

    name_p = [r["arms"]["name"]["precision"] for r in results.values()]
    sym_p = [r["arms"]["symbol"]["precision"] for r in results.values()]
    name_p = [p for p in name_p if p is not None]
    sym_p = [p for p in sym_p if p is not None]
    coll_done = [t for t in COLLISION_TICKERS if t in results]
    losses = [
        t
        for t in coll_done
        if (results[t]["arms"]["symbol"]["precision"] or 0.0)
        > (results[t]["arms"]["name"]["precision"] or 0.0)
    ]
    metrics = {
        "tickers_asked": len(asked),
        "tickers_done": len(results),
        "name_scored": len(name_p),
        "symbol_scored": len(sym_p),
        "name_precision": _mean(name_p),
        "symbol_precision": _mean(sym_p),
        "collision_tickers_done": len(coll_done),
        "collision_losses": len(losses),
    }
    verdicts = _verdicts(
        {"results": results, "tauric_missing": tauric is None}, th, min_scored, asked, asked
    )
    not_configured = ["tauric"] if tauric is None else []
    return {
        "metrics": metrics,
        "results": results,
        "verdicts": verdicts,
        "not_checked": not_checked,
        "notes": notes,
        "not_configured": not_configured,
        "sources_used": [] if tauric is None else ["tauric"],
        "budget": f"{budget.used} of {budget.max_calls} calls",
    }
