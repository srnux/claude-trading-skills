# Data-Source Eval Runner Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Build `scripts/evals/data_source_eval.py`. It runs the live evals E1 (price agreement), E4 (calendar, analyst and rates coverage) and E5 (news relevance). It also has a `snapshot` mode that collects the history E2 (quote freshness) and E11 (event odds) need over time. The results decide whether the Tauric-first routes from the port stay.

**Architecture:** There is one CLI with subcommands: `e1`, `e4`, `e4-score`, `e5`, `snapshot` and `e2-score`. Each eval is a module under `scripts/evals/`:
- Pure comparison functions, which take rows or dicts and return metrics.
- A thin `run_*` function, which takes injected source objects and so can be tested with fakes.

The sources are the vendored clients of `skills/swing-candidate-metrics/scripts/`, called **directly, one source at a time**. The evals bypass the router, because the router is the thing being judged. Reports go to `reports/data_source_eval_<eval>_<date>.{json,md}`. Snapshots are appended as JSON Lines to a git-ignored directory.

**Tech Stack:** Python 3.11 (repo dev env), stdlib plus PyYAML, and pytest with fakes. It reuses the vendored `_tauric_data.py`, `_alpaca_data.py`, `fmp_client.py`, `_event_odds.py`, `_fx.py` and `catalysts.py` from swing-candidate-metrics.

**Spec:** `docs/plans/2026-12-04-tauric-port-and-routing.md`, section **Evals** (rows E1, E2, E4, E5, E11). Background is in `docs/plans/tradingagents-swing-integration.md`.

## Global Constraints

- Unit tests never touch the network. Every `run_*` takes its sources as arguments; tests pass fakes. The root `conftest.py` already clears `TAURIC_API_KEY`.
- Never print or commit keys. Never copy anything from `state/` into code, tests, fixtures, config or docs.
- Keys come from the environment, the same as the clients: `TAURIC_API_KEY` (or the TradingAgents credentials file), `FMP_API_KEY`, `ALPACA_API_KEY`/`ALPACA_SECRET_KEY`. A source with no key is reported as `not configured` and its comparisons are skipped, never failed.
- News is searched by company name. **Sole exception:** E5's comparison arm sends the bare ticker as the query, because measuring that is E5's purpose. No other code path may do it.
- Every USD amount in a human-readable report is followed by its EUR value via `_fx.py` (`$182.40 (€168.30)`). Ratios, basis points, counts and percentages carry no EUR.
- The user is a beginner. Every metric in a Markdown report gets a one-line plain-language meaning next to it, and every verdict line says what it decides.
- Every live run has a call budget: `--max-calls` (default 600, counted across all sources). When it is reached the run stops cleanly and the report says which items were not checked. "Not checked" is never counted as a pass.
- Do not modify generated or vendored files or the client templates. The evals call private `TauricData._call` / `_get` where the public methods drop fields an eval needs (E2 `price_time`). This is eval-only, and each such call site carries a comment saying so.
- ruff with line length 100; ruff format; codespell clean.
- Do not add the evals to CI or to `run_all_tests.sh` beyond the unit tests in `scripts/tests/` (already collected by `pytest scripts/tests`).

## Decisions taken here (review these)

- **D1. Basis-matched comparisons instead of un-adjusting Tauric.** The spec un-adjusts Tauric closes via `corporate-actions`. The Tauric client has no corporate-actions method, and adding one means a template change across 18 clients. E1 instead compares each pair **on the same basis**:
  - Tauric close (split and dividend adjusted) against FMP `adjClose`.
  - Alpaca close (split only) against FMP `close`.
  
  FMP is the reference in both pairs. Volumes are compared Alpaca against FMP, and Tauric against FMP. If FMP rows carry no `adjClose`, the Tauric pair is reported as `not comparable (no FMP adjClose)`.
- **D2. E2 measures price error against the latest trade, not timestamp lag.** The Alpaca route builds its quotes from daily bars, so it has no meaningful quote time. For each snapshot, the reference is Alpaca's latest trade (`/v2/stocks/trades/latest`). E2 records the absolute price difference in bp for the Tauric quote and for the Alpaca-route quote. Tauric's `stale` flag counts as correct when it equals `age > 900 s`, judged only inside the regular session (09:30–16:00 ET). Here "age" is the latest trade's timestamp minus Tauric's `price_time`.
  - **Rule:** Tauric stays first in `quotes` if its median price error is ≤ the Alpaca route's and its stale flag is correct ≥ 99% of the time.
  - Market cap presence is counted too.
- **D3. E5 relevance is judged deterministically, and an LLM or the user spot-checks.**
  - An article is relevant when its title or URL slug contains the cleaned company name (`catalysts.clean_company_name`) or one of the ticker's configured aliases, ignoring case, as whole words.
  - The runner also writes a judging sheet with a 10% random sample (fixed seed) for a manual or LLM check. The spec allows an LLM judge with a fixed rubric.
  - The "symbol" arm is `news_search(<ticker>)`, the bare ticker as text, matching the spec's `symbol=`.
- **D4. Snapshots stay local for now.** `snapshot` appends to `--out-dir` (default `evals-data/snapshots/`, git-ignored).
  - **Scheduling:** documented with a Windows Task Scheduler helper (`scripts/evals/register_snapshot_tasks.ps1`). Odds are taken daily at 22:30 local time; quotes every 30 min on weekdays from 15:00 to 22:30 local time. The helper is **not run** by the implementer; the user runs it.
  - **GitHub alternative:** a GitHub schedule only runs from `main` and its artifacts expire, so that move is a later decision.
- **D5. E11 scoring (Brier, ZQ futures) is out of scope.** It needs resolved markets, which takes months. This plan only captures snapshots in a shape that scoring can use later: question, outcome, price, volume, close time and source. E4's after-the-fact earnings accuracy *is* in scope as `e4-score`, because it can run as soon as reports exist.
- **D6. Universes are fixed lists in config**, so runs are reproducible and cost a known number of calls:
  - **E1:** the S&P 500 health care constituents, taken from the GitHub datasets CSV that the `github_csv` source already uses, filtered on `GICS Sector == "Health Care"`, plus SPY. The list is fetched at run time and its date is recorded; `--symbols` overrides it.
  - **E4 analyst:** a fixed-seed sample of 100 S&P 500 names (`--sample`).
  - **E5:** the 40 tickers in config.
  - **E2:** 20 liquid tickers in config.

## Review Focus

1. **A source returns fewer sessions than another.** Sessions are aligned by date, never by index. Unmatched dates count as `missing` for the side that lacks them and are excluded from the difference stats.
2. **Tauric marks recent bars provisional** (`provisional_dates`; LH showed 5 sessions). Provisional sessions are reported separately and excluded from the pass thresholds, and the report states how many were excluded.
3. **The budget or a rate limit hits mid-run.** The report still writes, and the unchecked symbols are listed. A `quota`/`rate_limited` TauricError stops Tauric calls for the rest of the run, mirroring the router's circuit breaker.
4. **E5 collision tickers** (A, F, T, C, ON, ALL, KEY, LOW, IT) appear as ordinary words in titles. The relevance match uses the company name or aliases, never the ticker. A title containing "On" must not count for ON Semiconductor.
5. **A snapshot run outside market hours or on a holiday** still writes a line, marked `session: closed`, and `e2-score` leaves it out of the stale-flag accuracy.

Each item is pinned by a test in the task that owns the code; the test names are listed in those tasks.

---

## File Structure

| File | Responsibility |
|---|---|
| `scripts/evals/__init__.py` | Package marker (empty). |
| `scripts/evals/_sources.py` | Loads the vendored clients from `skills/swing-candidate-metrics/scripts`. Builds `Sources` (Tauric, Alpaca, FMP, Alpaca-trades fetcher, event odds). Holds `CallBudget`. |
| `scripts/evals/_report.py` | Writes the JSON and Markdown reports, adds metric explanations and verdict lines. Formats USD with EUR. |
| `scripts/evals/e1_prices.py` | Session alignment, bp differences, volume agreement, thresholds, `run_e1`. |
| `scripts/evals/e4_coverage.py` | Earnings-date agreement, analyst-target presence, T-bill key, `run_e4`, `score_e4`. |
| `scripts/evals/e5_news.py` | Relevance matcher, precision@8, judging sheet, `run_e5`. |
| `scripts/evals/snapshots.py` | Quote and odds snapshot capture (`run_snapshot`), `score_e2`. |
| `scripts/evals/data_source_eval.py` | CLI: argparse subcommands; builds the real sources and calls `run_*`. |
| `scripts/evals/register_snapshot_tasks.ps1` | Registers the two Windows scheduled tasks. Not run in this plan. |
| `config/evals/data-source-evals.yaml` | Thresholds, E2 and E5 ticker lists with aliases, sample sizes, budget defaults. |
| `scripts/tests/test_eval_*.py` | One test file per module. |
| `.gitignore` | Adds `evals-data/`. |
| `docs/dev/data-source-evals.md` | How to run each eval, what each decides, the cost in calls, and scheduling. |

---

### Task 1: Shared plumbing (sources, budget, report writer, config, CLI skeleton)

**Files:**
- Create: `scripts/evals/__init__.py`, `scripts/evals/_sources.py`, `scripts/evals/_report.py`, `scripts/evals/data_source_eval.py`, `config/evals/data-source-evals.yaml`
- Modify: `.gitignore` (add `evals-data/`)
- Test: `scripts/tests/test_eval_plumbing.py`

**Interfaces:**
- Produces:
  - `class BudgetExhausted(Exception)`.
  - `class CallBudget`: `__init__(self, max_calls: int)`, `spend(self, n: int = 1) -> None` (raises `BudgetExhausted` once the next call would exceed the budget), properties `used: int` and `remaining: int`.
  - `@dataclass Sources`, with fields `tauric`, `alpaca`, `fmp`, `latest_trades`, `event_odds`, `notes: list[str]`. `tauric`, `alpaca` and `fmp` may be None and hold the vendored client objects. `latest_trades` is a `Callable[[list[str]], dict[str, dict]] | None`. `event_odds` is the `_event_odds` module or None.
  - `build_sources(budget: CallBudget) -> Sources`. Imports the vendored modules from `skills/swing-candidate-metrics/scripts` (via `sys.path` insert), builds each client with its `from_env`, and wraps each client in a proxy that spends 1 budget unit per method invoked through it, including the private `_call`/`_rate_limited_get` the evals use. A method that pages internally, such as `daily_bars` walking several windows, counts as 1; the docs say the budget is approximate for that reason. For FMP it forces FMP-only routing for the eval by setting `MARKET_DATA_ROUTES="bars_levels=fmp;bars_returns=fmp;quotes=fmp"` and restoring the old value afterwards (context manager `fmp_only()`). Missing keys add `"<source>: not configured"` to `notes`.
  - `alpaca_latest_trades(symbols: list[str], http_get=None) -> dict[str, dict]`. Calls GET `https://data.alpaca.markets/v2/stocks/trades/latest?symbols=A,B&feed=<ALPACA_DATA_FEED or sip>` with headers `APCA-API-KEY-ID`/`APCA-API-SECRET-KEY` and a 30 s timeout. Returns `{sym: {"price": float, "time": iso-str}}`. It never puts a key in an error message.
  - `load_config(path: str | None = None) -> dict`. Reads `config/evals/data-source-evals.yaml`.
  - `write_report(eval_id: str, result: dict, explanations: dict[str, str], out_dir: str = "reports", today: str | None = None) -> tuple[str, str]`. Writes `data_source_eval_<eval_id>_<YYYY-MM-DD>.json` and `.md` and returns both paths.
    - The Markdown holds a title, run time, sources used and not configured, budget used, a metrics table (metric | value | what it means) and a "Verdict" section built from `result["verdicts"]`, each with a `decides` text.
    - It also lists `result["not_checked"]` when that is non-empty.
  - `usd(amount: float, fx) -> str`. Returns `"$182.40 (€168.30)"`, or `"$182.40"` with the note in the header when fx is None.

Config keys (exact):

```yaml
version: 1
budget: {max_calls: 600}
e1:
  days: 252
  thresholds: {median_abs_bp: 2.0, share_over_10bp: 0.005, volume_tolerance: 0.05, volume_share_within: 0.95, missing_share: 0.002}
e2:
  stale_after_seconds: 900
  symbols: [AAPL, MSFT, NVDA, AMZN, GOOGL, META, JPM, XOM, UNH, LH, JNJ, PG, KO, V, MA, HD, LLY, AVGO, COST, SPY]
e4:
  analyst_sample: 100
  seed: 20261204
  thresholds: {earnings_correct: 0.98, targets_present: 0.95}
  tbill_queries: ["3-month treasury bill", "3 month t-bill secondary market rate"]
e5:
  limit: 8
  judge_sample_share: 0.10
  seed: 20261204
  threshold_precision: 0.9
  tickers:            # ticker: [aliases]; the cleaned Tauric profile name is always added
    LH: [Labcorp]
    A: [Agilent]
    F: [Ford]
    T: [AT&T]
    C: [Citigroup, Citi]
    "ON": [onsemi, ON Semiconductor]
    ALL: [Allstate]
    KEY: [KeyCorp]
    LOW: ["Lowe's", Lowes]
    IT: [Gartner]
    # plus 30 ordinary names, chosen by the implementer from large caps across sectors, with aliases
```

`ON` is quoted because YAML reads a bare ON as a boolean.

- [ ] **Step 1: Write failing tests** in `scripts/tests/test_eval_plumbing.py`:
  - `test_budget_stops_at_limit`: `CallBudget(2)`; two `spend()` calls are fine and the third raises `BudgetExhausted`; `used == 2`.
  - `test_build_sources_without_keys_reports_not_configured`: with `TAURIC_API_KEY`, `FMP_API_KEY`, `ALPACA_API_KEY` and `ALPACA_SECRET_KEY` removed via monkeypatch, `build_sources` gives `tauric is None`, `alpaca is None`, `fmp is None`, `latest_trades is None`, and `notes` contains `"tauric: not configured"`.
  - `test_fmp_only_restores_routes`: set `MARKET_DATA_ROUTES="quotes=alpaca"`; inside `fmp_only()` it starts with `bars_levels=fmp`; afterwards it is `"quotes=alpaca"` again. When the variable was unset beforehand, it is unset afterwards.
  - `test_latest_trades_parses_and_hides_key`: a fake `http_get` returns `{"trades":{"LH":{"p":381.4,"t":"2026-12-04T17:32:06Z"}}}` and the result is `{"LH":{"price":381.4,"time":"2026-12-04T17:32:06Z"}}`. When the fake raises an error whose text contains the key value, the raised error's message does not contain the key.
  - `test_config_loads_on_as_string`: `"ON" in load_config()["e5"]["tickers"]`.
  - `test_write_report_markdown_has_meaning_and_verdict`: `write_report("e1", {"metrics": {"median_abs_bp": 1.2}, "verdicts": [{"name": "tauric bars", "pass": True, "decides": "Tauric stays in bars_returns"}], "not_checked": ["XYZ"]}, {"median_abs_bp": "typical close difference in basis points (1 bp = 0.01%)"}, out_dir=tmp_path, today="2026-12-04")`.
    - The `.md` contains `typical close difference`, `Tauric stays in bars_returns` and `XYZ`.
    - The `.json` round-trips.
  - `test_usd_formats_with_eur`: `usd(182.4, FakeFx(rate=1.0838))` gives `"$182.40 (€168.30)"`. Look up the fx object's API in `_fx.py`: `FxRate` and its USD→EUR helper.
- [ ] **Step 2: Run** `uv run python -m pytest scripts/tests/test_eval_plumbing.py -q -p no:cacheprovider`. Expected: FAIL (module not found).
- [ ] **Step 3: Implement** the files above. In `data_source_eval.py`, define argparse subcommands `e1`, `e4`, `e4-score`, `e5`, `snapshot` and `e2-score`. Each one takes `--max-calls`, `--out-dir` and `--eurusd`/`--no-eur` (via `_fx.add_cli_flags`), and each handler stays a stub that exits 2 with "not implemented" until its task lands. Add `evals-data/` to `.gitignore`.
- [ ] **Step 4: Run** the same command. Expected: all pass. Run `uv run python scripts/evals/data_source_eval.py --help`; it lists the six subcommands.
- [ ] **Step 5: Commit** `feat(evals): eval runner plumbing (sources, budget, report, config)`.

---

### Task 2: E1 price agreement

**Files:**
- Create: `scripts/evals/e1_prices.py`
- Modify: `scripts/evals/data_source_eval.py` (wire `e1`)
- Test: `scripts/tests/test_eval_e1.py`

**Interfaces:**
- Consumes: `Sources`, `CallBudget`, `BudgetExhausted`, `write_report`, `load_config` (Task 1).
- Produces:
  - `align(a: list[dict], b: list[dict], field: str) -> dict`. Rows are dicts with `date` (YYYY-MM-DD) and `field`. Returns `{"pairs": [(date, va, vb)], "missing_a": [dates], "missing_b": [dates]}`, aligned by date in either input order.
  - `bp_diffs(pairs) -> list[float]`. Returns `abs(va - vb) / vb * 10000` and skips pairs where `vb` is 0 or None.
  - `close_stats(diffs: list[float], thresholds: dict) -> dict`. Returns `{"n", "median_abs_bp", "share_over_10bp", "pass_median", "pass_tail"}`.
  - `volume_stats(pairs, thresholds) -> dict`. Returns `{"n", "share_within", "pass"}`; a pair is within when `abs(va - vb) / vb <= volume_tolerance`.
  - `run_e1(sources: Sources, symbols: list[str], cfg: dict, budget: CallBudget) -> dict`. Returns a result dict for `write_report`:
    - `metrics`: per-pair aggregates over all symbols, for the pairs `tauric_vs_fmp_adj` and `alpaca_vs_fmp`, plus `missing_share` per source.
    - `per_symbol`: the detail per symbol.
    - `provisional_excluded`: a count.
    - `verdicts`: one per source. "Tauric bars" decides "Tauric keeps first place in bars_returns / stays in bars_levels"; "Alpaca bars" decides "Alpaca keeps first place in bars_levels".
    - `not_checked`.
- `universe_health_care(http_get=None) -> list[str]`. Reads `https://raw.githubusercontent.com/datasets/s-and-p-500-companies/main/data/constituents.csv` (check the exact URL the vendored clients use) and returns the Health Care symbols plus `SPY`.

Source calls per symbol, which are the only ones allowed:
- `sources.tauric.daily_bars(sym, days)`: use `rows`, and exclude `provisional_dates` from the stats.
- `sources.alpaca.daily_bars([syms…], days)`: batch it, which costs 1 budget unit per batch of 50.
- FMP: inside `fmp_only()`, call `sources.fmp.get_historical_prices(sym, days, purpose="returns")`. Use `close` and `adjClose` from its `historical` rows.

Close pairs follow D1. Volume uses the same pairs on `volume`.

- [ ] **Step 1: Write failing tests** (`scripts/tests/test_eval_e1.py`):
  - `test_align_by_date_not_index`: `a` has 03, 04 and 05; `b` has 04, 05 and 06, in reverse order. The pairs are 04 and 05, `missing_a == ["…06"]` and `missing_b == ["…03"]`.
  - `test_bp_diffs`: `(100.0, 100.02)` gives ≈ `2.0` (to 1e-6); a `vb` of 0 is skipped.
  - `test_close_stats_thresholds`: diffs `[1]*999 + [20]` give `median_abs_bp == 1`, `share_over_10bp == 0.001`, `pass_median` and `pass_tail` both True; with `[1]*990 + [20]*10`, `pass_tail` is False (0.01 > 0.005).
  - `test_volume_stats`: 95 pairs within 5% and 5 outside give `share_within == 0.95` and `pass` True.
  - `test_provisional_sessions_excluded` (Review Focus 2): a fake Tauric returns 5 rows, 2 of them listed in `provisional_dates`. Only 3 pairs are compared and `provisional_excluded == 2`.
  - `test_missing_source_not_failed`: with `sources.tauric = None`, the Tauric verdict is `{"pass": None, "reason": "not configured"}` and Alpaca is still evaluated.
  - `test_budget_exhausted_lists_unchecked` (Review Focus 3): `CallBudget(3)` with 5 symbols ends with the report written and the unchecked symbols in `not_checked`.
  - `test_quota_stops_tauric_only`: the fake Tauric raises a TauricError with kind `"quota"` on the first symbol. No further Tauric calls are made, Alpaca and FMP continue, and the notes say `tauric: quota`.
  - `test_no_adjclose_not_comparable`: FMP rows without `adjClose` give `tauric_vs_fmp_adj` with `"not comparable (no FMP adjClose)"`.
- [ ] **Step 2: Run** `uv run python -m pytest scripts/tests/test_eval_e1.py -q -p no:cacheprovider`. Expected: FAIL.
- [ ] **Step 3: Implement** `e1_prices.py` and wire `e1` in the CLI. Flags: `--symbols A,B` (default `universe_health_care()`) and `--days` (default from config). Explanations for every metric go in the module as `EXPLANATIONS: dict[str, str]`.
- [ ] **Step 4: Run** the same command; all pass. Run `uv run ruff check scripts/evals scripts/tests/test_eval_e1.py`; clean.
- [ ] **Step 5: Commit** `feat(evals): E1 price agreement`.

---

### Task 3: E4 coverage and after-the-fact earnings scoring

**Files:**
- Create: `scripts/evals/e4_coverage.py`
- Modify: `scripts/evals/data_source_eval.py` (wire `e4`, `e4-score`)
- Test: `scripts/tests/test_eval_e4.py`

**Interfaces:**
- Consumes: Task 1.
- Produces:
  - `earnings_agreement(tauric_dates: dict[str, str|None], fmp_dates: dict[str, str|None]) -> dict`. Returns `{"n_both", "same", "differ": [{"symbol","tauric","fmp"}], "tauric_only", "fmp_only"}`.
  - `targets_presence(answers: dict[str, dict|None]) -> dict`. Returns `{"n", "present", "share", "pass"}`; present means `target_mean_price` is not None.
  - `find_tbill(series_search, series_observations, queries) -> dict`. Returns `{"key": str|None, "observations": int, "pass": bool}`; it passes when a key resolves and has ≥ 1 observation.
  - `run_e4(sources, symbols_earnings: list[str], symbols_analyst: list[str], cfg, budget) -> dict`. In the result, the predictions in `predictions` are `{symbol: {"tauric": date|None, "fmp": date|None}}`. They are stored in the JSON, and `score_e4` reads them later.
  - `score_e4(report_paths: list[str], actuals: dict[str, list[str]]) -> dict`. `actuals` maps a symbol to its actual report dates. A prediction is correct if any actual report date falls in the window [predicted − 1 day, predicted + 1 day], to allow for before-open versus after-close timing. Only predictions whose date has passed are scored. Returns per-source `{"scored", "correct", "share", "pass"}` against `earnings_correct: 0.98`.
  - `fmp_earnings_calendar(fmp, start: str, end: str) -> dict[str, list[str]]`. Calls FMP stable `earnings-calendar?from=&to=` through the client's `_rate_limited_get`, an eval-only private call, as metrics.py already does. It returns symbol → dates, and the same function supplies `actuals` for `score_e4`. Actual means `epsActual` is not None.
- Earnings symbols: the E2 list. Analyst symbols: a seeded sample of `analyst_sample` from the S&P 500 CSV (reuse `universe` reading from Task 2: factor it into `_sources.py` as `sp500_constituents(http_get=None) -> list[dict]` with `symbol` and `sector`, and make `e1_prices.universe_health_care` use it).
- The Tauric earnings date comes from `calendar(sym)["earnings"]["earnings_date"]`. Analyst data comes from `analyst(sym)`. The T-bill check uses `series_search` and `series_observations`.

- [ ] **Step 1: Write failing tests**:
  - `test_earnings_agreement_counts`.
  - `test_targets_presence_threshold`: 95 of 100 present passes; 94 does not.
  - `test_find_tbill_first_query_without_obs_tries_next`.
  - `test_find_tbill_none`: `pass` is False and the verdict text says "rates_tbill drops Tauric".
  - `test_score_e4_only_past_dates`: a prediction dated after `today` is not scored.
  - `test_score_e4_one_day_tolerance`: predicted 2027-02-23 with actual 2027-02-24 is correct; actual 2027-02-26 is not.
  - `test_sample_is_seeded`: the same seed gives the same 100 symbols.
- [ ] **Step 2: Run** `uv run python -m pytest scripts/tests/test_eval_e4.py -q -p no:cacheprovider`. Expected: FAIL.
- [ ] **Step 3: Implement** `e4_coverage.py` and wire it up:
  - `e4` takes `--sample N`.
  - `e4-score` takes `--reports GLOB` (default `reports/data_source_eval_e4_*.json`) and fetches actuals from FMP for the span the predictions cover.
  - `e4-score` writes `data_source_eval_e4score_<date>`.
- [ ] **Step 4: Run** the tests and ruff; they pass and are clean.
- [ ] **Step 5: Commit** `feat(evals): E4 calendar, analyst and rates coverage with earnings scoring`.

---

### Task 4: E5 news relevance

**Files:**
- Create: `scripts/evals/e5_news.py`
- Modify: `scripts/evals/data_source_eval.py` (wire `e5`)
- Test: `scripts/tests/test_eval_e5.py`

**Interfaces:**
- Consumes: Task 1, and `catalysts.clean_company_name(name: str) -> str` from `skills/swing-candidate-metrics/scripts/catalysts.py` (import it via the same `sys.path` loader).
- Produces:
  - `is_relevant(article: dict, names: list[str]) -> bool`. Takes `article["article"]["title"]` and the URL path with `-` and `/` turned into spaces, and does a case-insensitive whole-word match of any name. Names with punctuation (`AT&T`, `Lowe's`) are matched literally with word boundaries on the outside.
  - `precision(articles: list[dict], names: list[str], k: int) -> float | None`. Relevant articles among the first `k`, divided by `min(k, len)`; None if there are no articles.
  - `run_e5(sources, tickers: dict[str, list[str]], cfg, budget) -> dict`. Per ticker:
    - It gets the name from `tauric.profile(sym)["instrument"]["name"]`, cleaned; it falls back to the first alias if no profile is available.
    - The name arm is `news_search(<cleaned name>, limit=8)`. The symbol arm is `news_search(<ticker>, limit=8)`, the only symbol-text call permitted (Global Constraints), with a comment saying so.
    - It records the precision of both arms.
    - **Verdicts:**
      - Name precision overall ≥ 0.9 decides "keep the no-symbol-only-news rule".
      - Name ≥ symbol on every collision ticker (`LH A F T C ON ALL KEY LOW IT`) decides the same rule.
  - `judge_sheet(results: dict, share: float, seed: int) -> str`. Markdown with a seeded random sample of articles: ticker, arm, title, URL, the automatic verdict, and an empty "human/LLM verdict" column. It also states the rubric: *relevant = the article is about this company, not just a word match*.
  - It is written next to the report as `data_source_eval_e5_judge_<date>.md`.

- [ ] **Step 1: Write failing tests**:
  - `test_on_word_is_not_onsemi` (Review Focus 4): the title "Stocks move on Fed news" with names `["onsemi","ON Semiconductor"]` is False; "onsemi raises guidance" is True.
  - `test_att_literal`: "AT&T beats estimates" with `["AT&T"]` is True; "Batting average" is False.
  - `test_url_slug_counts`: a title without the name but a URL `/2026/10/labcorp-lh-q3/` with names `["Labcorp"]` is True.
  - `test_precision_k`: 8 articles, 6 relevant, gives 0.75; no articles gives None.
  - `test_collision_rule`: with fake results where symbol precision beats name precision on `F`, the collision verdict fails and names `F`.
  - `test_no_tauric_not_configured`: with `sources.tauric = None`, the result says `not configured` and no verdict passes.
  - `test_judge_sheet_seeded_share`: 40 tickers × 2 arms × 8 articles is 640 rows; a share of 0.10 gives 64 rows, the same sample for the same seed.
- [ ] **Step 2: Run** `uv run python -m pytest scripts/tests/test_eval_e5.py -q -p no:cacheprovider`. Expected: FAIL.
- [ ] **Step 3: Implement**, and complete the config's 30 ordinary tickers with aliases.
- [ ] **Step 4: Run** the tests and ruff; they pass and are clean.
- [ ] **Step 5: Commit** `feat(evals): E5 news relevance with judging sheet`.

---

### Task 5: Snapshot mode (E2 quotes, E11 odds), E2 scoring, scheduling helper, docs

**Files:**
- Create: `scripts/evals/snapshots.py`, `scripts/evals/register_snapshot_tasks.ps1`, `docs/dev/data-source-evals.md`
- Modify: `scripts/evals/data_source_eval.py` (wire `snapshot`, `e2-score`), `CLAUDE.md` (one short "Data-source evals" subsection under Common Development Tasks, linking the doc)
- Test: `scripts/tests/test_eval_snapshots.py`

**Interfaces:**
- Consumes: Task 1. For odds, `_event_odds.load_topics()` and `_event_odds.fetch_topic(topic, now, cfg)` (returns `{"odds","notes","dropped","unavailable"}`).
- Produces:
  - `session_state(now_utc: datetime) -> str`. Returns `"regular"` for weekdays 09:30–16:00 America/New_York (zoneinfo), otherwise `"closed"`. Holidays count as `"closed"` when Alpaca's latest trade is older than 12 h. That check happens in `quote_snapshot`, so no holiday table is needed.
  - `quote_snapshot(sources, symbols, now_utc, budget) -> list[dict]`. One line per symbol with these fields:
    - `ts`, `session`, `symbol`;
    - `trade_price`, `trade_time` (Alpaca latest trade);
    - `tauric_price`, `tauric_time` (raw `price_time`), `tauric_stale`, `tauric_age_s`, `tauric_has_mcap`;
    - `alpaca_route_price` (from `sources.alpaca.quotes`).
    
    Raw Tauric quotes come from `sources.tauric._call("POST", "/v1/quotes", body=...)`. This is an eval-only private call, because `quotes()` drops `price_time`, and the call site carries a comment.
  - `odds_snapshot(event_odds, now_utc, budget) -> list[dict]`. One line per market per topic: `ts`, `topic`, `source`, `question`, `outcome`, `price`, `volume_usd`, `close_time`, `illiquid`, `url`. A topic with unavailable sources still writes one line `{"topic", "source", "unavailable": true, "note"}`.
  - `append_jsonl(lines, out_dir, kind, now_utc) -> str`. Writes `<out_dir>/<kind>/<YYYY-MM-DD>.jsonl` and creates directories.
  - `run_snapshot(sources, what: str, cfg, out_dir, now_utc, budget) -> dict`. `what` is one of `quotes|odds|all`. Returns counts per kind.
  - `score_e2(paths: list[str], stale_after: int) -> dict`. Returns:
    - `tauric_median_err_bp`, `alpaca_route_median_err_bp`, `stale_correct_share` (regular-session lines only), `mcap_present_share`, `n_lines`, `n_sessions`;
    - verdict "Tauric stays first in quotes" per D2, and a `pass: None, reason: "need 5 sessions"` until 5 distinct regular-session dates exist.
- `register_snapshot_tasks.ps1` registers `TradingSkills-EvalSnapshot-Quotes` and `TradingSkills-EvalSnapshot-Odds` (times per D4).
  - Each task runs `uv run --project <repo> python scripts/evals/data_source_eval.py snapshot --what <kind>` with the repo as working directory.
  - It takes `-RepoPath` as a parameter, holds no hard-coded user path, and has an `-Unregister` switch. It is **not executed** in this plan.
- `docs/dev/data-source-evals.md` gives, for each eval: what it measures, the command, the keys needed, the approximate number of calls, what the verdict decides, and when to rerun. It also covers the snapshot schedule and how to register and unregister it, and lists E3, E6–E10 and E11 scoring as "not in this runner", with a pointer to the plan.

- [ ] **Step 1: Write failing tests**:
  - `test_session_state_regular_and_closed`: 2026-12-04 15:00 UTC is regular, 2026-12-04 22:00 UTC is closed, and 2026-12-05 (a Saturday) is closed.
  - `test_quote_snapshot_fields` uses fake sources and checks all the fields.
  - `test_quote_snapshot_holiday_closed` (Review Focus 5): a regular-hours timestamp whose latest trade is 20 h old gives `session == "closed"`.
  - `test_odds_snapshot_unavailable_line`: `fetch_topic` reports unavailable `["kalshi"]`, which writes a line with `unavailable: true`.
  - `test_append_jsonl_appends`: two calls give two lines in one file.
  - `test_score_e2_rules`:
    - Lines across 5 regular dates, Tauric error 1 bp against Alpaca-route error 3 bp, and the stale flag right on 99 of 100 lines give a pass.
    - The stale flag right on 98 of 100 lines gives a fail.
    - Only 4 dates gives `pass: None`.
  - `test_score_e2_ignores_closed_for_stale`.
- [ ] **Step 2: Run** `uv run python -m pytest scripts/tests/test_eval_snapshots.py -q -p no:cacheprovider`. Expected: FAIL.
- [ ] **Step 3: Implement**, wire the CLI (`snapshot --what`, `--out-dir` default `evals-data/snapshots`; `e2-score --glob` default `evals-data/snapshots/quotes/*.jsonl`), and write the doc, the CLAUDE.md subsection and the PowerShell helper.
- [ ] **Step 4: Run** the tests and ruff; they pass and are clean. Run `uv run codespell --toml pyproject.toml scripts/ docs/dev/data-source-evals.md`; clean.
- [ ] **Step 5: Commit** `feat(evals): snapshot mode for E2/E11, E2 scoring, scheduling helper and docs`.

---

### Task 6: Live first run (controller, with the user's keys)

This is not a coding task. The controller runs it after Task 5 is reviewed. Keys are loaded per command from the user scope; they are never printed.

- [ ] `data_source_eval.py e1 --max-calls 300`. Expected: a report is written. Record the verdicts.
- [ ] `data_source_eval.py e4 --sample 100 --max-calls 300`. Expected: a report with the predictions stored.
- [ ] `data_source_eval.py e5 --max-calls 120`. Expected: a report plus the judging sheet.
- [ ] `data_source_eval.py snapshot --what all`. Expected: two JSONL files under `evals-data/snapshots/`.
- [ ] Report the results to the user in plain language, with what each verdict decides. **Do not change any route** from these results without the user's OK. Ask whether to register the scheduled tasks.

## Self-review notes

- **Spec coverage:**
  - E1 (with the D1 deviation), E2 (capture and score, with D2), E4 (including after-the-fact scoring) and E5 (including the 10% spot-check sheet) are covered, along with E11 capture.
  - Not covered, by design: E3, E6–E10, E11 scoring and the ZQ comparison. The docs list them.
- **Types:**
  - `Sources`, `CallBudget` and `write_report` are used with the same names in Tasks 2–5.
  - `sp500_constituents` is introduced in Task 3, and Task 2's `universe_health_care` is refactored onto it there.
