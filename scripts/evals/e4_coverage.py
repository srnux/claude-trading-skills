"""E4: does Tauric cover earnings dates, analyst targets and a 3-month T-bill series well enough.

The verdicts decide whether Tauric keeps its place in the earnings_next, analyst and rates_tbill
routing chains. Earnings dates can only be judged after the fact: ``run_e4`` stores its
predictions in the JSON report and ``score_e4`` compares them with the dates companies reported.
"""

from __future__ import annotations

import glob
import json
import random
import re
import sys
from datetime import date, timedelta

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

FMP_STABLE = "https://financialmodelingprep.com/stable"
STOP_KINDS = {"quota", "rate_limited", "not_configured"}
CALENDAR_WINDOW_DAYS = 90
TOLERANCE_DAYS = 1
DEFAULT_EARNINGS_CORRECT = 0.98
DEFAULT_TARGETS_PRESENT = 0.95
DEFAULT_MIN_SCORED = 30

NAME_EARNINGS = "Tauric earnings dates"
NAME_ANALYST = "Tauric analyst targets"
NAME_TBILL = "Tauric T-bill series"
DECIDES_EARNINGS = "Tauric keeps its place in the earnings_next routing chain"
DECIDES_ANALYST = "Tauric keeps its place in the analyst routing chain"
DECIDES_TBILL = "Tauric keeps its place in the rates_tbill routing chain"

EXPLANATIONS = {
    "earnings.n_both": "Companies where both Tauric and FMP gave a next earnings date.",
    "earnings.same": "Of those, how many have exactly the same date (more is better).",
    "earnings.differ_count": "How many have different dates; see earnings_differ for the list.",
    "earnings.tauric_only": "Companies only Tauric has a date for (FMP has none in the window).",
    "earnings.fmp_only": "Companies only FMP has a date for (Tauric has none).",
    "earnings.share_same": "Share of both-sourced companies with identical dates.",
    "analyst.n": "How many companies were asked for analyst price targets.",
    "analyst.present": "How many of them came back with an average price target.",
    "analyst.share": "Share with a target; 95% or more is needed to keep Tauric for analyst.",
    "analyst.pass": "True when enough companies have a target.",
    "tbill.key": "The Tauric series id found for the 3-month T-bill rate (empty means none).",
    "tbill.observations": "How many data points that series returned (need at least 1).",
    "tbill.pass": "True when a 3-month T-bill series was found and its newest value is under 45 days old.",
    "tauric.scored": "Tauric dates whose day has passed and could be checked against the report.",
    "tauric.correct": "Of those, how many were within 1 day of the real report date.",
    "tauric.share": "Share correct; 98% or more is needed to keep Tauric for earnings_next.",
    "tauric.unresolved": "Past Tauric dates with no real report date found (these block a pass).",
    "tauric.pass": "True when enough dates were right and none were unresolved.",
    "fmp.scored": "FMP dates whose day has passed and could be checked against the report.",
    "fmp.correct": "Of those, how many were within 1 day of the real report date.",
    "fmp.share": "Share correct (FMP is the reference; shown for comparison).",
    "fmp.unresolved": "Past FMP dates with no real report date found.",
    "fmp.pass": "True when enough dates were right and none were unresolved.",
}


# ---- pure helpers ------------------------------------------------------------------------


def analyst_sample(constituents: list[dict], n: int, seed: int) -> list[str]:
    """A seeded sample of symbols; the pool is sorted first so input order never matters."""
    symbols = sorted({r["symbol"] for r in constituents})
    return random.Random(seed).sample(symbols, min(n, len(symbols)))


def earnings_agreement(
    tauric_dates: dict[str, str | None], fmp_dates: dict[str, str | None]
) -> dict:
    n_both = same = 0
    differ: list[dict] = []
    tauric_only: list[str] = []
    fmp_only: list[str] = []
    for sym in sorted(set(tauric_dates) | set(fmp_dates)):
        t, f = tauric_dates.get(sym), fmp_dates.get(sym)
        if t and f:
            n_both += 1
            if t == f:
                same += 1
            else:
                differ.append({"symbol": sym, "tauric": t, "fmp": f})
        elif t:
            tauric_only.append(sym)
        elif f:
            fmp_only.append(sym)
    return {
        "n_both": n_both,
        "same": same,
        "differ": differ,
        "tauric_only": tauric_only,
        "fmp_only": fmp_only,
    }


def targets_presence(
    answers: dict[str, dict | None], threshold: float = DEFAULT_TARGETS_PRESENT
) -> dict:
    n = len(answers)
    present = sum(1 for a in answers.values() if a and a.get("target_mean_price") is not None)
    share = present / n if n else None
    return {
        "n": n,
        "present": present,
        "share": share,
        "pass": None if share is None else share >= threshold,
    }


def _obs_count(obs) -> int:
    if isinstance(obs, list):
        return len(obs)
    if isinstance(obs, dict):
        for field in ("data", "observations", "rows", "values"):
            if isinstance(obs.get(field), list):
                return len(obs[field])
    return 0


_THREE_MONTH = re.compile(r"(?<![0-9a-z])3m(?![a-z0-9])|3[ _-]?month", re.IGNORECASE)
TBILL_MAX_AGE_DAYS = 45


def _obs_rows(obs) -> list:
    if isinstance(obs, list):
        return obs
    if isinstance(obs, dict):
        for field in ("data", "observations", "rows", "values"):
            if isinstance(obs.get(field), list):
                return obs[field]
    return []


def _latest_end(obs) -> date | None:
    """Newest ``period.end`` among the observations (None when no row carries a date)."""
    ends = []
    for row in _obs_rows(obs):
        end = ((row or {}).get("period") or {}).get("end") if isinstance(row, dict) else None
        try:
            ends.append(date.fromisoformat(str(end)[:10]))
        except ValueError:
            continue
    return max(ends) if ends else None


def _is_tbill_3m(hit: dict) -> bool:
    text = f"{hit.get('key') or ''} {hit.get('name') or ''}"
    return bool(_THREE_MONTH.search(text)) and "bill" in text.lower()


def find_tbill(series_search, series_observations, queries: list[str], today: str | None = None):
    """A 3-month T-bill series whose newest observation is at most 45 days old.

    A hit qualifies only when its key or name says 3-month and T-bill. Any series that merely
    has data is not enough: a stale or wrong series would not replace the current rate.
    """
    now = date.fromisoformat(today) if today else date.today()
    stale: tuple[str, date | None] | None = None
    seen: set[str] = set()
    for query in queries:
        for hit in series_search(query) or []:
            key = hit.get("key") if isinstance(hit, dict) else None
            if not key or key in seen or not _is_tbill_3m(hit):
                continue
            seen.add(key)
            obs = series_observations(key, 5)
            count = _obs_count(obs)
            latest = _latest_end(obs)
            if count >= 1 and latest is not None and (now - latest).days <= TBILL_MAX_AGE_DAYS:
                return {
                    "key": key,
                    "observations": count,
                    "latest": latest.isoformat(),
                    "pass": True,
                    "reason": f"a 3-month T-bill series was found; latest value {latest}",
                }
            if stale is None or (latest or date.min) > (stale[1] or date.min):
                stale = (key, latest)
    if stale is not None:
        key, latest = stale
        reason = (
            f"latest value {latest} is older than {TBILL_MAX_AGE_DAYS} days"
            if latest is not None
            else "latest value date unreadable"
        )
        return {"key": key, "observations": 0, "pass": False, "reason": reason}
    return {
        "key": None,
        "observations": 0,
        "pass": False,
        "reason": "no 3-month T-bill series: rates_tbill drops Tauric",
    }


def _in_window(predicted: str, actuals: list[str]) -> bool:
    p = date.fromisoformat(predicted)
    return any(abs((date.fromisoformat(a) - p).days) <= TOLERANCE_DAYS for a in actuals)


def score_e4(
    report_paths: list[str],
    actuals: dict[str, list[str]],
    today: str | None = None,
    threshold: float = DEFAULT_EARNINGS_CORRECT,
    min_scored: int = DEFAULT_MIN_SCORED,
) -> dict:
    """Score stored predictions against real report dates (past predictions only)."""
    cutoff = today or date.today().isoformat()
    seen: set[tuple[str, str, str | None]] = set()
    per_source = {
        "tauric": {"scored": 0, "correct": 0, "unresolved": 0},
        "fmp": {"scored": 0, "correct": 0, "unresolved": 0},
    }
    not_checked: list[str] = []
    missing: list[tuple[str, str]] = []
    scored_dates: list[str] = []
    for path in report_paths:
        with open(path, encoding="utf-8") as fh:
            predictions = json.load(fh).get("predictions") or {}
        for sym, by_source in predictions.items():
            for source, predicted in (by_source or {}).items():
                if source not in per_source or (source, sym, predicted) in seen:
                    continue
                seen.add((source, sym, predicted))
                if not predicted:
                    missing.append((source, sym))
                    continue
                if predicted >= cutoff:
                    item = f"pending: {sym} {predicted}"
                    if item not in not_checked:
                        not_checked.append(item)
                    continue
                found = actuals.get(sym) or []
                if not found:
                    per_source[source]["unresolved"] += 1
                    not_checked.append(f"{source} {sym} {predicted} (no actual report date)")
                    continue
                per_source[source]["scored"] += 1
                scored_dates.append(predicted)
                if _in_window(predicted, found):
                    per_source[source]["correct"] += 1
    # A missing prediction for a company that did report in the scored span is a miss.
    if scored_dates:
        lo = date.fromisoformat(min(scored_dates)) - timedelta(days=TOLERANCE_DAYS)
        hi = date.fromisoformat(max(scored_dates)) + timedelta(days=TOLERANCE_DAYS)
    for source, sym in missing:
        reported = scored_dates and any(
            lo <= date.fromisoformat(a) <= hi for a in actuals.get(sym) or []
        )
        if reported:
            per_source[source]["scored"] += 1
        else:
            not_checked.append(f"no prediction: {source} {sym}")
    verdicts = []
    for source, stats in per_source.items():
        scored = stats["scored"]
        stats["share"] = stats["correct"] / scored if scored else None
        if scored < min_scored or stats["unresolved"]:
            stats["pass"] = None
        else:
            stats["pass"] = stats["share"] >= threshold
    t = per_source["tauric"]
    if t["unresolved"]:
        total = t["scored"] + t["unresolved"]
        reason = f"incomplete coverage: {t['scored']} of {total} past dates scored"
    elif t["scored"] < min_scored:
        reason = f"too few scored: {t['scored']} of {min_scored} needed"
    else:
        reason = None
    verdicts.append(
        {
            "name": NAME_EARNINGS,
            "pass": t["pass"],
            "reason": reason
            or (f"{t['correct']} of {t['scored']} dates within {TOLERANCE_DAYS} day of the report"),
            "decides": DECIDES_EARNINGS,
        }
    )
    return {
        "today": cutoff,
        "tauric": per_source["tauric"],
        "fmp": per_source["fmp"],
        "metrics": {"tauric": per_source["tauric"], "fmp": per_source["fmp"]},
        "verdicts": verdicts,
        "not_checked": not_checked,
        "notes": [],
    }


# ---- FMP ---------------------------------------------------------------------------------


def fmp_earnings_calendar(
    fmp, start: str, end: str, actual_only: bool = False
) -> dict[str, list[str]]:
    """symbol -> sorted report dates from FMP's stable earnings-calendar.

    ``actual_only`` keeps rows where ``epsActual`` is set, i.e. companies that already reported.
    """
    # eval-only private call: the public FMP client has no earnings-calendar method for this.
    rows = fmp._rate_limited_get(
        f"{FMP_STABLE}/earnings-calendar", {"from": start, "to": end}, quiet=True
    )
    out: dict[str, list[str]] = {}
    for row in rows if isinstance(rows, list) else []:
        if not isinstance(row, dict) or not row.get("symbol") or not row.get("date"):
            continue
        if actual_only and row.get("epsActual") is None:
            continue
        out.setdefault(row["symbol"], []).append(str(row["date"])[:10])
    return {s: sorted(set(d)) for s, d in out.items()}


def fetch_actuals(fmp, start: str, end: str) -> dict[str, list[str]]:
    """Actual report dates over [start, end], fetched in 90-day chunks."""
    merged: dict[str, list[str]] = {}
    lo, hi = date.fromisoformat(start), date.fromisoformat(end)
    while lo <= hi:
        chunk_end = min(lo + timedelta(days=CALENDAR_WINDOW_DAYS), hi)
        part = fmp_earnings_calendar(fmp, lo.isoformat(), chunk_end.isoformat(), actual_only=True)
        for sym, days in part.items():
            merged[sym] = sorted(set(merged.get(sym, [])) | set(days))
        lo = chunk_end + timedelta(days=1)
    return merged


# ---- the run -----------------------------------------------------------------------------


class _TauricStop(Exception):
    """Tauric said quota/rate-limit/not-configured: stop asking it."""


def run_e4(
    sources: Sources,
    symbols_earnings: list[str],
    symbols_analyst: list[str],
    cfg: dict,
    budget: CallBudget,
) -> dict:
    th = cfg.get("thresholds") or {}
    today = cfg.get("today") or date.today().isoformat()
    notes = list(sources.notes)
    tauric, fmp = sources.tauric, sources.fmp
    not_configured = [n for n, s in (("tauric", tauric), ("fmp", fmp)) if not s]
    not_checked: list[str] = []
    state = {"exhausted": False, "stopped": None}

    def ask(fn, *args):
        try:
            return fn(*args)
        except TauricError as exc:
            if exc.kind in STOP_KINDS:
                state["stopped"] = exc.kind
                notes.append(f"tauric: {exc.kind}")
                raise _TauricStop from None
            raise

    # FMP reference: the next earnings dates in the next 90 days.
    fmp_next: dict[str, str] = {}
    fmp_calendar_ok = False
    if fmp is not None:
        end = (date.fromisoformat(today) + timedelta(days=CALENDAR_WINDOW_DAYS)).isoformat()
        try:
            for sym, days in fmp_earnings_calendar(fmp, today, end).items():
                upcoming = [d for d in days if d >= today]
                if upcoming:
                    fmp_next[sym] = upcoming[0]
            fmp_calendar_ok = True
        except BudgetExhausted:
            state["exhausted"] = True
        except Exception as exc:  # noqa: BLE001 - one source failing must not stop the eval
            notes.append(f"fmp: error {type(exc).__name__} on the earnings calendar")

    # Earnings dates from Tauric.
    tauric_dates: dict[str, str | None] = {}
    earnings_done: list[str] = []
    if tauric is not None and not state["exhausted"]:
        for sym in symbols_earnings:
            if state["exhausted"] or state["stopped"]:
                break
            try:
                answer = ask(tauric.calendar, sym)
            except _TauricStop:
                break
            except BudgetExhausted:
                state["exhausted"] = True
                break
            except TauricError as exc:
                notes.append(f"tauric: {exc.kind} on {sym}")
                if exc.kind not in TAURIC_MISS_KINDS:
                    not_checked.append(f"earnings {sym} (tauric: {exc.kind})")
                    continue
                answer = None  # Tauric does not have it: a missing date, counted against it
            tauric_dates[sym] = ((answer or {}).get("earnings") or {}).get("earnings_date")
            earnings_done.append(sym)

    # T-bill series.
    tbill: dict | None = None
    if tauric is not None and not state["exhausted"] and not state["stopped"]:
        try:
            tbill = ask(
                find_tbill,
                tauric.series_search,
                tauric.series_observations,
                cfg["tbill_queries"],
                today,
            )
        except _TauricStop:
            pass
        except BudgetExhausted:
            state["exhausted"] = True
        except TauricError as exc:
            notes.append(f"tauric: {exc.kind} on the T-bill search")

    # Analyst targets.
    answers: dict[str, dict | None] = {}
    if tauric is not None and not state["exhausted"] and not state["stopped"]:
        for sym in symbols_analyst:
            if state["exhausted"] or state["stopped"]:
                break
            try:
                answers[sym] = ask(tauric.analyst, sym)
            except _TauricStop:
                break
            except BudgetExhausted:
                state["exhausted"] = True
                break
            except TauricError as exc:
                notes.append(f"tauric: {exc.kind} on {sym}")
                if exc.kind in TAURIC_MISS_KINDS:
                    answers[sym] = None  # Tauric does not have it: a missing target
                else:
                    not_checked.append(f"analyst {sym} (tauric: {exc.kind})")

    # Everything not processed is listed once, with the reason.
    if tauric is None:
        why = "tauric not configured"
    elif state["exhausted"]:
        why = "budget exhausted"
        notes.append("budget: call budget reached")
    elif state["stopped"]:
        why = f"tauric {state['stopped']}"
    else:
        why = None
    failed_items = {n.split(" (")[0] for n in not_checked}
    if why:
        for sym in symbols_earnings:
            if sym not in tauric_dates and f"earnings {sym}" not in failed_items:
                not_checked.append(f"earnings {sym} ({why})")
        for sym in symbols_analyst:
            if sym not in answers and f"analyst {sym}" not in failed_items:
                not_checked.append(f"analyst {sym} ({why})")
        if tbill is None:
            not_checked.append(f"T-bill series ({why})")
    elif tbill is None:
        not_checked.append("T-bill series (tauric call failed, see notes)")
    if fmp is None:
        not_checked.append("FMP earnings reference (fmp not configured)")
    elif not fmp_calendar_ok:
        not_checked.append("FMP earnings reference (calendar not fetched, see notes)")

    # Metrics.
    done = set(earnings_done)
    agreement = earnings_agreement(
        {s: tauric_dates.get(s) for s in done}, {s: fmp_next.get(s) for s in done}
    )
    analyst = targets_presence(answers, th.get("targets_present", DEFAULT_TARGETS_PRESENT))
    n_both = agreement["n_both"]
    metrics = {
        "earnings": {
            "n_both": n_both,
            "same": agreement["same"],
            "differ_count": len(agreement["differ"]),
            "tauric_only": len(agreement["tauric_only"]),
            "fmp_only": len(agreement["fmp_only"]),
            "share_same": agreement["same"] / n_both if n_both else None,
        },
        "analyst": analyst,
        "tbill": (
            {k: tbill[k] for k in ("key", "observations", "pass")} if tbill else "not checked"
        ),
    }
    predictions = {
        s: {"tauric": tauric_dates.get(s), "fmp": fmp_next.get(s)} for s in earnings_done
    }

    # Verdicts: a pass or fail needs every requested item answered.
    n_e, n_a = len(symbols_earnings), len(symbols_analyst)
    if tauric is None:
        v_earn = (None, "tauric not configured")
        v_an = (None, "tauric not configured")
        v_tb = (None, "tauric not configured")
    else:
        if len(earnings_done) < n_e:
            v_earn = (None, f"incomplete coverage: {len(earnings_done)} of {n_e} companies")
        else:
            v_earn = (
                None,
                f"{agreement['same']} of {n_both} dates agree with FMP; whether Tauric is right "
                "is only known after the dates pass: run e4-score then",
            )
        if len(answers) < n_a:
            v_an = (None, f"incomplete coverage: {len(answers)} of {n_a} companies")
        elif analyst["pass"] is None:
            v_an = (None, "no companies asked")
        else:
            v_an = (
                analyst["pass"],
                f"{analyst['present']} of {analyst['n']} companies have a price target",
            )
        if tbill is None:
            v_tb = (None, "incomplete coverage: the T-bill search did not finish")
        else:
            v_tb = (tbill["pass"], tbill["reason"])
    verdicts = [
        {
            "name": NAME_EARNINGS,
            "pass": v_earn[0],
            "reason": v_earn[1],
            "decides": DECIDES_EARNINGS,
        },
        {"name": NAME_ANALYST, "pass": v_an[0], "reason": v_an[1], "decides": DECIDES_ANALYST},
        {"name": NAME_TBILL, "pass": v_tb[0], "reason": v_tb[1], "decides": DECIDES_TBILL},
    ]
    return {
        "metrics": metrics,
        "predictions": predictions,
        "earnings_differ": agreement["differ"],
        "verdicts": verdicts,
        "not_checked": not_checked,
        "notes": notes,
        "not_configured": not_configured,
        "sources_used": [n for n in ("tauric", "fmp") if n not in not_configured],
        "budget": f"{budget.used} of {budget.max_calls} calls",
    }


def load_reports(pattern: str) -> list[str]:
    return sorted(glob.glob(pattern))
