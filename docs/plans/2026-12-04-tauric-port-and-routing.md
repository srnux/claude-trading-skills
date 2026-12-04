# Tauric Data Source, Routing and TradingAgents Port: Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Bring the useful parts of TradingAgents into claude-trading-skills:
- the Tauric data source
- per-capability routing to the better source
- the risk, statistics and indicator maths
- the swing research methods

It also adds event odds from Polymarket and Kalshi as context for market regime and event risk. Then measure the routes with evals, so they rest on data rather than assumption.

**Architecture:**
- Tauric becomes a third vendored data client (`_tauric_data.py`), next to `_alpaca_data.py`. It is generated from `scripts/fmp_client/` by the same generator and covered by the same drift gate.
- A vendored route table (`_data_routes.py`) gives each capability an ordered source chain. The FMP core template asks the router instead of hard-coding "Alpaca first".
- The TradingAgents compute code is ported to two stdlib-only vendored modules, `_riskstats.py` and `_indicators.py`.
- A new skill, `swing-candidate-metrics`, produces the extra columns for `/swing` step 6. Two new agents serve `/swing --deep`.

**Tech Stack:**
- Python 3.11 (vendored code must stay 3.9-compatible), stdlib only (urllib) in vendored modules
- pytest, ruff, and the existing generators and drift gates

**Spec:**
- this document's "Design" section
- `docs/plans/tradingagents-swing-integration.md` (the differences and the lessons from the healthcare run)
- Source facts, ported from:
  - TradingAgents `src/data/tauric/*` (client)
  - TradingAgents `src/compute/{risk,correlation,indicators,series}.ts` (maths)
  - TradingAgents `specs/agents/{quant,risk}.md` (methods)

## Global Constraints

- Vendored modules: stdlib only and Python 3.9 syntax (ruff targets py39), because packaged skills must run on 3.9.
- Generated or vendored files are never hand-edited. Change the template, then run the generator or sync script. Each new shared module gets a `--check` drift gate in pre-commit and in `ci.yml` ("Metadata + Workflow checks").
- Ported TradingAgents code is Apache-2.0. Each ported file starts with `# Portions Copyright 2026 Tauric Research, Apache-2.0; ported and modified for claude-trading-skills.` Add `third_party/TradingAgents-LICENSE` (a copy of their LICENSE).
- Key handling:
  - Tauric key: the `TAURIC_API_KEY` environment variable first, then the `"tauric"` field of `$TRADINGAGENTS_HOME/credentials.json` or `~/.tauric/tradingagents/credentials.json`.
  - Send it as `Authorization: Bearer <key>`.
  - Never print it. Reuse the `_redact_key` pattern and add a Bearer-token redaction.
- Base URL `https://api.tauric.ai`, 30-second timeout, request header `User-Agent: claude-trading-skills`.
- Unit tests never touch the network. The root `conftest.py` keeps `MARKET_DATA_SOURCE=fmp`. Add `TAURIC_API_KEY` removal to the same autouse fixture.
- **Back-compatibility:** with no Tauric key and no `MARKET_DATA_ROUTES`, every existing client behaves byte-for-byte as today (Alpaca, then FMP, then yfinance where present). Existing tests must pass unchanged.
- **EUR display:**
  - Every USD amount in a human-readable report is followed by its EUR value, `$182.40 (€168.30)`, via `_fx.py` (rate = USD per EUR, EUR = USD / rate).
  - Sizing maths stays in USD.
  - JSON gets `*_eur` sibling fields and an `fx` block.
- Lint, coverage and line length:
  - `ruff check` and `ruff format --check` with line length 100.
  - Coverage: 70% default for new skills; 85% if a module is added to a high-bar skill.

## Design

### D0. Answers to the open questions (user, 2026-12-04)

| Question (handout section 2) | Answer | Effect on the plan |
|---|---|---|
| Route order before E1–E4 pass | **Tauric first** (plan default) | `DEFAULT_ROUTES` as in D1. It applies only when a Tauric key is present; with no key, behaviour is unchanged. |
| `TAURIC_API_KEY` as a GitHub Actions secret | **Yes** | The user adds the secret. The Task 4 canary job and the scheduled evals run live once it exists; until then they are skipped. |
| `--deep` | **Flag** (plan default) | Plain `/swing` adds only the metric columns; `--deep` runs the Quant and Risk agents (at most 5 candidates). |
| Journal | **Yes, link the report** | Task 9: when a thesis is registered for a candidate, the `--deep` report is attached with `trader-memory-core`'s `link_report` (`thesis_store.py`), skill `swing-deep`. |
| Kalshi tickers | Confirmed live in Task 10 Step 0 | The confirmed `topics.yaml` is shown to the user before anything relies on it. |

### D1. Route table

Each capability has an ordered source chain. Rules for moving to the next source:
- **Fall back on:** not configured, unsupported, unavailable, rate limited, quota exhausted, or rejected.
- **Also fall back on an empty answer.** TradingAgents did not do this.
- **Stop the chain on:** `no_data` from a source that answered authoritatively (404 `delisted`/`not_found`) or `invalid` (422).
- **Record:** every answer carries `dataSource`, and `route_notes` lists the sources that failed and why.

The default chain for each capability is below. Every "Tauric first" entry is **provisional** until evals E1–E4 confirm it (see Evals).

| Capability | Default chain | Why |
|---|---|---|
| `bars_levels` (prices for levels, stops, patterns and volume) | alpaca → fmp → tauric | Needs split-only, "as traded" prices that match the broker. Alpaca uses `adjustment=split`; FMP `close` is split-adjusted. Tauric bars are split- **and** dividend-adjusted (no parameter to change it), so they come last here. |
| `bars_returns` (returns, volatility, VaR, beta, correlation) | tauric → fmp(adjClose) → alpaca | Total-return maths needs dividend-adjusted prices. Tauric also flags provisional and missing sessions. |
| `quotes` | tauric → alpaca → fmp | Tauric has a stale flag, market cap and a batch of 50 per call. Alpaca quotes are derived from bars and have no market cap. |
| `universe_sp500` (constituents with GICS sector) | fmp → github_csv | Tauric has no constituent list. Unchanged. |
| `universe_screener` (filters on cap, sector, volume) | fmp | Tauric `screen` ranks only by a statement line. Unchanged. |
| `earnings_next` (one ticker's next date) | tauric → fmp(earnings-calendar filtered) → yfinance | Tauric's per-ticker calendar is clean. yfinance is kept for EU names. |
| `earnings_calendar` (market-wide window) | fmp | Tauric has no market-wide calendar. Unchanged. |
| `economic_calendar` | fmp → fxmacrodata | Unchanged |
| `analyst` (targets, rating, EPS estimates) | tauric → fmp(analyst-estimates) | FMP gives estimates without a target spread on lower tiers. |
| `profile` | tauric → fmp | Tauric has 5 multiples, cash and debt; FMP fields are needed by existing parsers. Route Tauric only where the consumer maps fields (`swing-candidate-metrics`); existing consumers stay on FMP until Phase D. |
| `statements`, `ratios`, `key_metrics` | fmp (unchanged now) | Tauric statements are SEC-sourced, but their line names differ from FMP's camelCase. Migrating them is Phase D, gated on eval E3. |
| `institutional`, `insider` | tauric → fmp → finviz(scrape) | Tauric carries 13F coverage flags. New for insider trades. |
| `news` | tauric(**query by company name**) → none | Symbol search collides (LH returned Lufthansa articles, even as `XNYS:LH`). A symbol-only news call is not allowed in code. |
| `filing_sections` | tauric | New capability |
| `rates_tbill` (risk-free rate) | tauric(series or `markets/rates/yield-curve`) → fmp(treasury-rates) | Eval E4 must confirm a T-bill key exists. In the healthcare run it was missing. |
| `eu_bars`, `eu_earnings` | yfinance | Tauric serves US-listed securities only |
| `fx_eurusd` | `_fx.py` (Yahoo) | Unchanged |
| `event_odds` (market-priced odds of macro and policy events) | kalshi + polymarket, **both shown, not a fallback chain** | They are two independent markets. Showing both, with liquidity, makes disagreement visible. Kalshi is a regulated exchange with defined resolution rules; Polymarket has broader topic coverage. Context only: it never feeds a gate or a size. |

**Overrides:**
- Override form: `MARKET_DATA_ROUTES="quotes=alpaca,fmp;bars_returns=fmp"`. Unknown capabilities or sources print an error and exit 2.
- `MARKET_DATA_SOURCE=fmp` keeps its current meaning: FMP only for bars and quotes. It wins over `MARKET_DATA_ROUTES` for those two.

### D2. Ported compute

Port these exactly, following the TradingAgents formulas listed in the survey:
- `risk_of`: window returns (calendar windows), annualised return (span ≥ 90 days), sample volatility × √periods (n ≥ 20) and 20-day volatility, historical VaR95 / ES (k = ceil(0.05·n), n ≥ 100), Sharpe, Sortino (downside RMS over all days), max drawdown with the recovery date, Calmar, best and worst day.
- `relative_of`: beta, its standard error, correlation, R², alpha, tracking error, information ratio; at least 60 shared returns.
- `correlate`: Pearson correlation on shared dates.
- Indicators: SMA; EMA seeded with an SMA (TA-Lib style); Wilder RSI; MACD with the TA-Lib seed; Bollinger with population standard deviation; Wilder ATR; ADX with ±DI; stochastic; ROC; crossing detection (equal values are skipped, events listed newest first); window facts (start, end, min, max, OLS slope).

**Out of scope here (YAGNI for swing):** `optimize_portfolio`, `dcf`, `portfolio_risk`. They are listed in Phase D.

### D3. Methods ported as agents and rules

- Cite every figure: a report path and JSON field, e.g. `reports/swing_metrics_…json#LH.var95`.
- Derived figures come from script output, never mental arithmetic.
- Quant and Risk agents work independently, and the lead reconciles them. Where two levels conflict, use the one that two independent fetches agree on.
- Search news by company name.
- Use analyst targets as a ceiling check.
- Gates beat research: no agent output can turn REVIEW_REQUIRED into GO.

## Review Focus

1. **No Tauric key** (most users, and CI): every client behaves exactly as today, with no new warnings on stderr. A test is in Task 3.
2. **Ambiguous or non-US symbol to Tauric** (409 `ambiguous_instrument`, `RHM.DE`, `^GSPC`): it must fall back quietly and never raise. A test is in Task 1, and a symbol guard in Task 2.
3. **Empty or provisional last bar** (LLY's 12-02 bar came back empty): the bar is excluded from closes and flagged in `route_notes` or `provisional_dates`. It never counts as a zero or a stale close. A test is in Task 1, and in Task 6 as a NaN guard.
4. **Price-basis mix-up:** levels or stops computed from dividend-adjusted bars, or returns from split-only bars. Each consumer asks for `bars_levels` or `bars_returns` explicitly. A test is in Task 3, with a fake Tauric whose basis is `split_dividend_adjusted`.
5. **Quota exhausted or 429 halfway through a run:** the run continues on the next source, with a note, and makes no second Tauric call for that capability during the run (circuit open). A test is in Task 2.

---

## Phase A: Data layer

### Task 1: Tauric client `_tauric_data.py` (vendored, with contract test)

**Files:**
- Create: `scripts/fmp_client/tauric_data.py.tmpl`, `scripts/fmp_client/tauric_data_contract_test.py.tmpl`
- Modify: `scripts/generate_fmp_client.py` (`_targets`: also emit `_tauric_data.py` and `tests/test_tauric_data_contract.py` for every registered skill)
- Modify: `.pre-commit-config.yaml` (add `_tauric_data` and `test_tauric_data_contract` to the `fmp-client-drift` trigger `files:` regex)
- Modify: `conftest.py` (autouse fixture also clears `TAURIC_API_KEY`)
- Create: `third_party/TradingAgents-LICENSE`

**Interfaces:**
- Produces:
  - `class TauricError(Exception)` with `kind: str` (one of `not_configured, unsupported, unavailable, rate_limited, quota, rejected, invalid, no_data`), `code: str|None`, `retry_after_s: float|None`.
  - `class TauricData`:
    - `__init__(api_key, base_url="https://api.tauric.ai", timeout=30)`; injectable `_http(method, url, headers, body) -> tuple[int, dict, bytes]`; `calls_made: int`.
    - `TauricData.from_env() -> TauricData | None`
    - `daily_bars(symbol, days) -> BarsResult | None`. `BarsResult` is a dict with:
      - `rows`: FMP-shaped (`date, open, high, low, close, adjClose, volume`), most recent first, with `close == adjClose` and `dataSource: "tauric"`.
      - `price_basis`, `provisional_dates: list[str]`, `missing_sessions: int`, `complete: bool|None`.
    - `quotes(symbols) -> dict[str, dict]`: FMP-style quote keys plus `marketCap`, `stale`, `dataSource`.
    - `calendar(symbol) -> dict|None`; `analyst(symbol) -> dict|None`; `profile(symbol) -> dict|None`
    - `news_search(query, since=None, until=None, limit=10, **filters) -> list[dict]`: there is deliberately **no** symbol parameter.
    - `insider_transactions(symbol, since=None) -> list[dict]`; `institutional_holders(symbol) -> dict|None`
    - `series_search(q) -> list[dict]`; `series_observations(key, limit=30) -> dict|None`

- [ ] **Step 1: Write failing contract tests** in the template, using a fake `_http`:
  - `test_from_env_none_without_key`
  - `test_from_env_reads_credentials_file(tmp_path, monkeypatch)`: sets `TRADINGAGENTS_HOME`; the file holds `{"tauric":"k-12345678"}`.
  - `test_bearer_header_and_key_redacted_in_errors`: a raised `TauricError` message does not contain the key.
  - `test_daily_bars_splits_windows_over_366_days`: `days=500` makes two calls; the second `end` equals the first answer's `coverage.continue_end`.
  - `test_daily_bars_rows_most_recent_first_and_fmp_shaped`
  - `test_unsettled_bar_reported_as_provisional`
  - `test_bar_with_null_close_dropped_and_counted`: assert `missing_sessions == 1` and the date is not in rows.
  - `test_error_mapping`, parametrized over (status, code, kind):
    - (429, `rate_limit_exceeded`, `rate_limited`)
    - (403, `quota_exhausted`, `quota`)
    - (401, `invalid_api_key`, `rejected`)
    - (409, `ambiguous_instrument`, `unsupported`)
    - (404, `delisted`, `no_data`)
    - (422, None, `invalid`)
    - (503, None, `unavailable`)
  - `test_retry_after_header_parsed`
  - `test_quotes_batches_50_per_post`: 60 symbols make 2 POSTs.
  - `test_news_search_has_no_symbol_parameter`: `inspect.signature`.
- [ ] **Step 2: Run the generator and the tests to verify they fail.**
  - Run: `python3.11 scripts/generate_fmp_client.py && python3.11 -m pytest skills/vcp-screener/scripts/tests/test_tauric_data_contract.py -q`
  - Expected: FAIL (`TauricData` not defined).
- [ ] **Step 3: Implement `tauric_data.py.tmpl`.**
  - Error-kind mapping order: exactly the TradingAgents `failureKind` order (≥500 → unavailable; then storage_full/quota/rate/auth/unsupported/invalid/no_data by code; then by status).
  - **No automatic retries, except:** one retry after a 429 when `Retry-After` is 60 seconds or less. This matches the FMP core convention.
- [ ] **Step 4: Regenerate and run all contract tests.**
  - Run: `python3.11 scripts/generate_fmp_client.py && python3.11 scripts/generate_fmp_client.py --check && python3.11 -m pytest skills/*/scripts/tests/test_tauric_data_contract.py -q`
  - Expected: PASS; `--check` exits 0.
- [ ] **Step 5: Commit.** `feat(data): add vendored Tauric client with contract tests`

### Task 2: Route table and router `_data_routes.py`

**Files:**
- Create: `scripts/fmp_client/data_routes.py.tmpl` (vendored as `_data_routes.py` by the generator), `scripts/tests/test_data_routes.py`

**Interfaces:**
- Consumes: `TauricError.kind` (Task 1).
- Produces:
  - `DEFAULT_ROUTES: dict[str, tuple[str, ...]]`, holding the table in D1 verbatim.
  - `resolve_chain(capability: str, env: Mapping[str,str] = os.environ) -> tuple[str, ...]`
  - `class Router`:
    - `__init__(sources: dict[str, Callable[..., Any]], env=os.environ)`
    - `fetch(capability, *args, **kw) -> RoutedResult` with `data`, `source: str|None` and `notes: list[str]`.
  - Each source callable returns data or `None` (empty), or raises an exception with `.kind`.
  - `FALLBACK_KINDS = {"not_configured","unsupported","unavailable","rate_limited","quota","rejected"}`. A source that raises `quota` or `rate_limited` is skipped for the rest of the router's life (circuit open).
  - `is_tauric_symbol(symbol) -> bool`: same regex as `is_us_equity_symbol`. Non-matching symbols skip Tauric with the note `"tauric: skipped (non-US symbol)"`.

- [ ] **Step 1: Write failing tests:**
  - `test_default_chain_quotes_tauric_first`
  - `test_env_override_parses_and_validates`: an unknown source raises `SystemExit(2)`.
  - `test_market_data_source_fmp_forces_fmp_for_bars_and_quotes`
  - `test_empty_answer_falls_back_with_note`
  - `test_no_data_stops_chain`
  - `test_quota_opens_circuit_for_rest_of_run`: the second `fetch` makes no Tauric call.
  - `test_non_us_symbol_skips_tauric` (`RHM.DE`, `^GSPC`)
  - `test_all_sources_fail_returns_none_with_all_notes`
- [ ] **Step 2: Run** `python3.11 -m pytest scripts/tests/test_data_routes.py -q`. Expected: FAIL.
- [ ] **Step 3: Implement the template and add it to `_targets`**, and to the drift-gate regex.
- [ ] **Step 4: Regenerate, then run** the tests and `--check`. Expected: PASS.
- [ ] **Step 5: Commit.** `feat(data): per-capability source routing`

### Task 3: Route the core client's bars and quotes through the router

**Files:**
- Modify: `scripts/fmp_client/core_template.py.tmpl` (lines ~228 `self._alpaca = …`, ~440 `_alpaca_history`, ~462/490 `get_historical_prices`)
- Modify: `scripts/fmp_client/extensions/family_a_quote.py.tmpl` (`get_quote`, `get_batch_quotes`, `get_batch_historical`)
- Modify: `scripts/fmp_client/specials/{canslim,macro,market_top,garp}.py.tmpl` (same three call sites)
- Test: `scripts/tests/test_alpaca_market_data.py` (unchanged, must still pass) and new `scripts/tests/test_core_routing.py`

**Interfaces:**
- Consumes: `Router`, `TauricData.daily_bars`, `TauricData.quotes`, `AlpacaDailyBars`.
- Produces:
  - `FMPClient.get_historical_prices(symbol, days, purpose="levels")`. `purpose` is `"levels"` or `"returns"`; the default keeps today's behaviour.
  - `FMPClient.last_route_notes: list[str]`
  - Rows carry `dataSource`.

- [ ] **Step 1: Write failing tests** in `test_core_routing.py`, using the vcp-screener vendored client with fake sources:
  - `test_no_tauric_key_behaviour_identical`: same rows and same calls as today, and stderr is empty apart from the existing lines.
  - `test_levels_never_uses_dividend_adjusted_when_split_only_available`
  - `test_returns_prefers_tauric_adjusted`
  - `test_quotes_tauric_first_then_alpaca_for_missing`
  - `test_route_notes_exposed`
- [ ] **Step 2: Run them.** Expected: FAIL.
- [ ] **Step 3: Implement.** Build the `Router` once in `__init__` from the available sources (`alpaca`, `tauric`, `fmp`, plus `yfinance` in the specials). Keep the cache keys and add `purpose` to them.
- [ ] **Step 4: Regenerate all 17 clients and run the full suite.**
  - Run: `python3.11 scripts/generate_fmp_client.py && bash scripts/run_all_tests.sh`
  - Then run the 17-skill `package_skills.py --check` command from the PR template.
  - Expected: all pass; packages regenerated without drift.
- [ ] **Step 5: Commit.** `feat(data): route bars and quotes by purpose`

### Task 4: Integration metadata, contracts and canary

**Files:**
- Modify: `skills-index.yaml` (new integration id `tauric`, type `market_data`, on every generated consumer with `requirement: optional`)
- Modify: `scripts/generate_catalog_from_index.py:234` (add `"tauric"` to the paid ids) and `render_api_matrix` (a Tauric column), then regenerate `CLAUDE.md` and the READMEs.
- Create: `config/provider-contracts/tauric/{history,quotes,calendar,analyst,news-search}.v1.json`, as minimal JSON Schemas of the fields we read.
- Modify: `scripts/check_provider_contracts.py` (provider `tauric`), `.github/workflows/fmp-contract-canary.yml` (a second job using the `TAURIC_API_KEY` secret)
- Modify: `docs/dev/provider-contracts.md`, and the `CLAUDE.md` "API Key Management" section (Tauric key, routes, `MARKET_DATA_ROUTES`)

- [ ] **Step 1: Write failing tests:**
  - `scripts/tests/test_provider_contracts_tauric.py::test_fixture_answers_validate`, with recorded Tauric answers for LH from 2026-12-02 saved under `config/provider-contracts/tauric/fixtures/`.
  - `test_api_matrix_has_tauric_column`
- [ ] **Step 2: Run them.** Expected: FAIL.
- [ ] **Step 3: Implement**, then run the generators: `generate_catalog_from_index.py`, `generate_skill_docs.py`, `build_snapshot.py`.
- [ ] **Step 4: Run** the whole PR-template gate list. Expected: all green.
- [ ] **Step 5: Commit.** `chore(data): register Tauric integration, contracts and canary`

## Phase B: Compute port

### Task 5: `_riskstats.py` (returns and risk, beta, correlation)

**Files:**
- Create: `scripts/riskstats/riskstats.py`, `scripts/riskstats/consumers.txt` (first consumer: `swing-candidate-metrics`), `scripts/sync_riskstats.py` (copy of the `sync_fx.py` pattern, with `--check`)
- Create: `scripts/tests/test_riskstats.py`, `scripts/tests/fixtures/tradingagents/LH_1y.json` (bars) and `LH_returns_risk.json` (expected outputs)
- Modify: `.pre-commit-config.yaml` and `ci.yml` (add `sync_riskstats.py --check`)

**Interfaces:**
- Produces:
  - `risk_of(dates: list[str], closes: list[float], periods_per_year=252, risk_free_pct=0.0) -> dict` with keys:
    - `returns` (`1w, 1m, 3m, 6m, 1y, ytd`), `total`, `annualized`
    - `vol`, `vol_20d`, `var95`, `es95`
    - `sharpe`, `sortino`, `calmar`
    - `max_drawdown` (`depth, peak_date, trough_date, recovered_date`)
    - `best_day`, `worst_day`, `notes`
  - Percentages are rounded to 2 decimals; ratios to 3.
  - `relative_of(asset: tuple[list[str], list[float]], bench: tuple[...], risk_free_pct=0.0) -> dict` with keys `beta, beta_se, corr, r2, alpha, tracking_error, info_ratio`.
  - `correlate(series: dict[str, tuple[list[str], list[float]]]) -> dict` with `labels`, `matrix` and `observations`.

- [ ] **Step 1: Capture the parity fixture.** No MCP session is needed.
  - Dump 1 year of LH and SPY bars, oldest first, as `{"dates","highs","lows","closes"}`, using `TauricData.daily_bars` from Task 1. Save them as `scripts/tests/fixtures/tradingagents/{LH,SPY}_1y.json`.
  - Build TradingAgents once: `npm ci && npm run build` in `C:\Users\LukaEngels\private\TradingAgents`.
  - Run the reference script from the handout's appendix A. It calls TradingAgents' compiled `riskOf`, `relativeOf`, `correlate` and `indicatorsOf`:
    `node tradingagents_oracle.mjs <TradingAgents repo> LH_1y.json SPY_1y.json 2026-10-01 LH_expected.json`
  - Commit the bars and the expected JSON. These are the parity fixtures for Tasks 5 and 6.
  - Sanity values seen in the 2026-12-03 research session (bars through 2026-12-02). A fresh capture may differ slightly because the last sessions were provisional:
    - vol 24.27%, vol_20d 20.99%
    - VaR 2.11%, ES 2.88%
    - Sharpe 1.73, Sortino 2.848, Calmar 3.535
    - max drawdown −13.41%, from 2026-02-11 to 2026-05-15, recovered 2026-07-23
    - 3m +15.1%, 6m +48.45%
- [ ] **Step 2: Write failing tests:**
  - `test_parity_with_tradingagents_lh`: every value in `LH_expected.json` (`risk`, `risk_rf45`, `relative`, `correlation`) matches exactly at TradingAgents' rounding.
  - `test_hand_computed_small_series`: a 5-point series with known drawdown and returns.
  - `test_var_needs_100_returns`: `var95 is None` and a note at n = 99.
  - `test_annualized_needs_90_days`
  - `test_beta_se_matches_closed_form`: synthetic y = 2x + noise; beta ≈ 2 within the standard error.
  - `test_correlate_aligns_on_shared_dates_only`
  - `test_nan_or_none_close_dropped_not_zero`
- [ ] **Step 3: Run them.** Expected: FAIL.
- [ ] **Step 4: Implement**, porting `risk.ts`, `correlation.ts` and `series.ts` with the Apache header.
- [ ] **Step 5: Run the tests and the sync check.** Expected: PASS.
- [ ] **Step 6: Commit.** `feat(compute): port returns/risk, beta, correlation from TradingAgents`

### Task 6: `_indicators.py` (indicators, crossings, window facts)

**Files:**
- Create: `scripts/riskstats/indicators.py` (synced by `sync_riskstats.py` as `_indicators.py`), `scripts/tests/test_indicators.py`, `scripts/tests/fixtures/tradingagents/LH_indicators.json`

**Interfaces:**
- Produces:
  - `sma(closes, n)`, `ema(closes, n)`, `rsi(closes, n=14)`, `macd(closes, 12, 26, 9) -> (line, signal, hist)`
  - `bollinger(closes, 20, 2) -> (upper, middle, lower, pct_b, bandwidth)`
  - `atr(h, l, c, 14)`, `adx(h, l, c, 14) -> (adx, plus_di, minus_di)`, `stochastic(h, l, c, 14, 3) -> (k, d)`, `roc(closes, 20)`
  - Every series is aligned to the input, oldest first, with `None` during warm-up.
  - `crossings(dates, a, b, from_date) -> {"since", "side", "events": [(date, "above"|"below")]}`, events newest first.
  - `facts(dates, values, from_date) -> {"start","end","change","min","max","min_date","max_date","slope"}`

- [ ] **Step 1: Use the fixture from Task 5, Step 1.** `LH_expected.json` already holds `indicators.columns` and `indicators.results` (crossings and facts) from `from=2026-10-01`. Sanity values from the research session:
  - RSI on 2026-12-02: 68.8192
  - ADX: 36.7963; +DI 28.8289; −DI 10.3705
  - MACD line 8.40647, signal 9.46786
  - SMA20 370.211; SMA50 341.616
  - MACD-vs-signal crossings: below 2026-11-17, above 2026-10-08
  - ADX crossed above 25 on 2026-10-30
- [ ] **Step 2: Write failing tests:**
  - `test_parity_with_tradingagents_lh`: every column in `LH_expected.json` to 1e-9, and the crossing dates exact.
  - `test_rsi_first_value_at_index_n`
  - `test_ema_seeded_with_sma`
  - `test_bollinger_population_sd`
  - `test_adx_first_value_at_2n_minus_1`
  - `test_crossing_skips_equal_values`
  - `test_warmup_is_none`
- [ ] **Step 3: Run them.** Expected: FAIL.
- [ ] **Step 4: Implement**, porting `indicators.ts`.
- [ ] **Step 5: Run the tests.** Expected: PASS.
- [ ] **Step 6: Commit.** `feat(compute): port indicators and crossings from TradingAgents`

## Phase C: Swing integration

### Task 7: New skill `swing-candidate-metrics`

**Files:**
- Create:
  - `skills/swing-candidate-metrics/SKILL.md`
  - `scripts/metrics.py`, `scripts/portfolio_reader.py`, `scripts/catalysts.py`
  - `scripts/tests/…`, `references/columns.md`
- Vendored by the generators: `fmp_client.py` (family A), `_tauric_data.py`, `_data_routes.py`, `_alpaca_data.py`, `_fx.py`, `_riskstats.py`, `_indicators.py`
- Modify: `scripts/fmp_client/registry.py` (new `SkillConfig`), `scripts/fx/consumers.txt`, `skills-index.yaml` (entry with integrations alpaca/fmp/tauric optional; at least one of fmp or alpaca is required), the docs generators' outputs, and `skill-packages/`

**Interfaces:**
- Consumes: Tasks 1–6.
- Produces: the CLI.
  ```
  python3 skills/swing-candidate-metrics/scripts/metrics.py \
    --tickers LH BDX ABBV --hold-days 15 \
    --portfolio state/portfolio.md --output-dir reports/
  ```
  It writes `reports/swing_metrics_<YYYY-MM-DD_HHMMSS>.{json,md}`. JSON is keyed by ticker. Fields per ticker:
  - `last_close`, `last_close_eur`, `data_sources`, `route_notes`, `provisional_dates`
  - `rs_vs_spy_3m`, `rs_vs_spy_6m` (excess return, percentage points)
  - `breakout_volume_ratio` (last volume / 50-day average volume)
  - `atr14`, `atr_pct`
  - `vol_1y`, `vol_20d`, `var95`, `es95`, `max_drawdown`, `calmar`
  - `beta`, `beta_se` (vs SPY)
  - `sigma_hold_pct` (vol × √(hold/252))
  - `next_earnings`, `earnings_in_hold: bool`
  - `analyst_target_mean`, `target_headroom_pct`
  - `catalysts` (Task 8)

  Plus the top-level blocks `correlation` (candidates plus holdings) and `fx`.
- `portfolio_reader.read_holdings(path) -> list[{"name","ticker","weight","venue"}]`. It maps Trade Republic names and tickers to tradable symbols: a German listing code paired with a US ticker (form `XYZ / ABC`) maps to the US ticker, and Xetra-only names map to `<TICKER>.DE`, which route via `eu_bars → yfinance`. The mapping table lives in `references/`. Tests use made-up names only; never copy real holdings from `state/`.
- Bar purposes: `breakout_volume_ratio` and `atr*` use `bars_levels`; return and risk fields use `bars_returns`.

- [ ] **Step 1: Write failing tests** using fakes, without network:
  - `test_columns_present_for_each_ticker`
  - `test_eur_after_every_usd_in_md`: a regex finds no `$` amount without a following `(€`.
  - `test_breakout_volume_uses_levels_bars`
  - `test_earnings_in_hold_flag`: a date 10 sessions out is inside a 15-session hold.
  - `test_portfolio_reader_maps_trade_republic_names`: uses a synthetic `portfolio.md` with **made-up numbers**. Never copy `state/`.
  - `test_correlation_includes_holdings`
  - `test_missing_tauric_degrades_gracefully`: analyst fields are null with a note, and the exit code is 0.
- [ ] **Step 2: Run** `python3.11 -m pytest skills/swing-candidate-metrics/scripts/tests -q`. Expected: FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** the tests, `generate_fmp_client.py --check`, `sync_fx.py --check`, `sync_riskstats.py --check`, `validate_skills_index.py --strict-metadata`, and `package_skills.py --check --skill swing-candidate-metrics`. Expected: all pass.
- [ ] **Step 5: Commit.** `feat(swing): candidate metrics skill (RS, volume, risk, correlation, EUR)`

### Task 8: Catalyst check by company name

**Files:**
- Modify: `skills/swing-candidate-metrics/scripts/catalysts.py` and its tests

**Interfaces:**
- Produces: `find_catalysts(ticker, company_name, bars, router, lookback=60, min_move_pct=2.0) -> list[dict]`.
  - For each session with a move of 2% or more (close to close, `bars_levels`) in the lookback, search `news` with the query `company_name` for that day and the day after.
  - Each result: `{"date","move_pct","status":"found"|"none","headline","publisher","published_at","searches":[...]}`.
  - Also: `earnings_in_hold`.
  - A `published_at` after the move's session plus 1 day is marked `"after_move"`.

- [ ] **Step 1: Write failing tests:**
  - `test_queries_use_company_name_not_ticker`: a fake router records the queries; the query for LH is "Labcorp…" and contains no bare `LH`.
  - `test_no_catalyst_lists_searches`
  - `test_publication_after_move_flagged`
  - `test_company_name_from_profile_route`: Tauric profile, then FMP profile, then the ticker as a last resort, with a note.
- [ ] **Step 2: Run them.** Expected: FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run them.** Expected: PASS.
- [ ] **Step 5: Commit.** `feat(swing): name-based catalyst check`

### Task 9: `/swing` step 6 and `--deep` with the ported agents

**Files:**
- Modify: `commands/swing.md`
  - Step 6 runs `swing-candidate-metrics` on every candidate that passed step 5. The table adds the columns Calmar, VaR95, beta, `sigma_hold_pct`, earnings in hold, target headroom, catalysts, and correlation with holdings, each cited as `report#field`.
  - Keep the "user picks" stop word for word.
- Modify: `workflows/swing-opportunity-daily.yaml` (`swing-candidate-metrics` as an optional skill, an artifact `candidate_metrics` produced by a new step 7b, and a `manual_review` line "news searched by company name")
- Create: `agents/swing-quant.md`, `agents/swing-risk.md`
  - Frontmatter in the repo's format: `name`, `description`, `model: sonnet`, `color`.
  - The body is ported from TradingAgents `specs/agents/quant.md` and `risk.md` plus the `technical-analysis` and `risk-assessment` skill text (Apache header). It is adapted to read `reports/*.json` and the scripts above instead of MCP tools, and carries the D3 rules.
- Modify: the `commands/swing.md` argument hint to `"[--deep] [tickers]"`. `--deep` briefs both agents in parallel for each candidate (capped at 5), after step 6 and before the user picks. Without a Tauric key, `--deep` still runs but its report says that news and analyst data are missing.
- Modify: `examples/workflows/swing-opportunity-daily/replay.yaml` and its golden `sample-run/`
- Test: `scripts/tests/test_workflow_replay_swing.py`

- [ ] **Step 1: Update the replay spec** with the new step, in `manual_contract` mode, and its golden artifact. Confirm it fails first.
  - Run: `python3.11 scripts/workflow_replay.py check --report /tmp/r.json`
  - Expected: FAIL (missing artifact).
- [ ] **Step 2: Implement** the command, workflow and agents.
- [ ] **Step 3: Run:**
  - `workflow_replay.py check`
  - `validate_skills_index.py --strict-workflows`
  - `generate_workflow_docs.py --check`
  - `pytest scripts/tests/test_workflow_replay_swing.py -q`

  Expected: all pass.
- [ ] **Step 4: Commit.** `feat(swing): metrics in step 6, --deep with ported quant/risk agents`

### Task 10: Event odds from Polymarket and Kalshi `_event_odds.py`

Task 10 is independent of Tasks 1 and 3–9 and can run in parallel. It only uses the `Router` notes convention from Task 2.

**Files:**
- Create: `scripts/event_odds/event_odds.py`, `scripts/event_odds/consumers.txt` (`swing-candidate-metrics`, `exposure-coach`), `scripts/sync_event_odds.py` (`--check`), `config/event-odds/topics.yaml`
- Create: `scripts/tests/test_event_odds.py`, `scripts/tests/fixtures/event_odds/{polymarket_public_search.json,kalshi_events.json}`
- Modify:
  - `skills/swing-candidate-metrics/scripts/metrics.py`: a top-level `market_events` block covering events that resolve inside the holding period.
  - `skills/exposure-coach/`: an "Event odds" section in its report, shown as context and labelled "not an input to the exposure decision".
  - `.pre-commit-config.yaml`, `ci.yml` (drift gate), `skills-index.yaml` (integrations `polymarket` and `kalshi`, type `market_data`, `requirement: optional`, note "public API, no key"), `config/provider-contracts/{polymarket,kalshi}/*.v1.json`

**Interfaces:**
- Produces:
  - `Odds` dict with:
    - `source` (`"polymarket"|"kalshi"`), `topic`, `question` (verbatim), `rules` (resolution text verbatim, or null)
    - `outcomes: [{"name","price"}]` (price in 0–1), `end_date`
    - `volume_usd`, `liquidity_usd|None`, `open_interest|None`, `spread|None`, `url`
    - `illiquid: bool`, `fetched_at`
  - `fetch_topic(topic: str, now: datetime, cfg=load_topics()) -> {"odds": list[Odds], "notes": list[str], "dropped": int}`
  - `events_in_window(start: date, end: date, topics=None) -> list[Odds]`
- `topics.yaml` maps each topic to the exact query for each source, so there is no fuzzy matching at run time:
  ```yaml
  fed_decision:
    polymarket: {query: "Fed decision December"}
    kalshi: {series: ["KXFEDDECISION"]}
    min_volume_usd: 50000
  ```
  Ship with these topics: `fed_decision`, `cpi`, `tariffs`, `government_shutdown`, `recession`. The series tickers must be checked against the live API in Step 0. The values above are placeholders.
- Polymarket:
  - Port of TradingAgents `src/data/polymarket/client.ts`: `GET https://gamma-api.polymarket.com/public-search?q=…&limit_per_type=…`.
  - Drop closed, archived, inactive and past-`endDate` markets.
  - Count malformed markets in `dropped`, never as empty.
  - A response the client cannot parse is `unavailable`, not an empty result.
  - Also read `description` into `rules`.
- Kalshi:
  - Public market data, no key: `GET {base}/events?series_ticker=…&status=open&with_nested_markets=true`.
  - Price = the mid of `yes_bid`/`yes_ask` (cents ÷ 100), or `last_price` when there is no two-sided quote.
  - `spread` = ask − bid; `rules` = `rules_primary`.
  - The base URL is configured in `topics.yaml`. Step 0 confirms it.
- Rules for both sources:
  - Read-only: no trading endpoints and no keys.
  - A 30-second timeout and one retry after a 429, per the Global Constraints.
  - `illiquid = volume_usd < min_volume_usd`. Reports show "illiquid" instead of the price.

- [ ] **Step 0: Verify the live APIs** (manual, network).
  - Confirm the Kalshi public base URL, the series tickers for each topic, and the Polymarket query strings. Do this by calling each endpoint once and saving the answers as fixtures.
  - Record the verification date in `topics.yaml` (`verified: 2026-12-..`).
- [ ] **Step 1: Write failing tests**, offline with the fixtures:
  - `test_polymarket_drops_closed_and_expired`
  - `test_polymarket_malformed_counted_not_empty`
  - `test_polymarket_unparseable_is_unavailable`
  - `test_kalshi_mid_price_from_cents`
  - `test_kalshi_last_price_when_one_sided`
  - `test_illiquid_flag_uses_topic_threshold`
  - `test_question_and_rules_verbatim`
  - `test_both_sources_returned_side_by_side`: there is no fallback; one source failing only adds a note.
  - `test_events_in_window_filters_by_end_date`
  - `test_no_network_in_tests`: a socket guard.
- [ ] **Step 2: Run** `python3.11 -m pytest scripts/tests/test_event_odds.py -q`. Expected: FAIL.
- [ ] **Step 3: Implement** `event_odds.py` (with the Apache header on the Polymarket part), the sync script and the two consumer changes.
  - In Markdown reports, `volume_usd` is shown with € per the EUR display rule.
  - The `swing-candidate-metrics` MD gets a "Market events in hold" table: topic, source, question, odds, volume, illiquid flag and URL.
- [ ] **Step 4: Run** the tests, `sync_event_odds.py --check`, `validate_skills_index.py --strict-metadata`, `check_provider_contracts.py check`, and the tests of both consumer skills. Expected: PASS.
- [ ] **Step 5: Commit.** `feat(events): Polymarket and Kalshi event odds as regime/hold-period context`

## Phase D: Follow-ups (separate plans, each gated on an eval)

- Move `statements`, `ratios` and `profile` for the existing consumers (canslim, garp, dividend_stable) to Tauric only if eval E3 passes. This needs a line-name mapping layer.
- `technical-analyst/check_weekly_price_action.py`: route through `bars_levels`. It is currently FMP only.
- Bring the stockbee screeners' own FMP clients under the generator.
- Merge the duplicate ATR, correlation and drawdown code into `_riskstats.py` / `_indicators.py`.
- Port `portfolio_risk`, `optimize_portfolio` and `dcf`, for `portfolio-manager` and `us-stock-analysis`.
- `rates_tbill` from Tauric into `macro-regime-detector`, if E4 passes.

---

## Evals

The routes in D1 are hypotheses. These evals decide them, and keep checking them afterwards. E1–E4 run as `scripts/evals/data_source_eval.py` (live, with keys). It writes `reports/data_source_eval_<date>.{json,md}`. Schedule it weekly next to the FMP canary, and run it once before Phase C ships.

| ID | What it measures | Method | Pass threshold (decides the route) |
|---|---|---|---|
| **E1 Price agreement** | Daily closes, Tauric vs Alpaca vs FMP | 1 year of bars for the S&P 500 healthcare constituents plus SPY. Compare each source's split-only close (Tauric's dividend-adjusted closes are first un-adjusted using `corporate-actions`) and volume. Count missing and provisional sessions. | Median absolute close difference < 2 bp; at most 0.5% of sessions above 10 bp; volume within 5% for 95% of sessions; missing sessions < 0.2%. A source failing this is moved down in `bars_*`. |
| **E2 Quote freshness** | Quotes during and after the session | Sample every 30 minutes over 5 sessions: price against the latest Alpaca trade, the `stale` flag against the actual age, market cap present. | Tauric stays first in `quotes` only if its median lag is no worse than Alpaca's and the `stale` flag is right ≥ 99% of the time. |
| **E3 Fundamentals accuracy** | Statements, against the filings | 30 names × 4 quarters × 6 lines (revenue, net income, operating cash flow, capex, total debt, cash), checked against SEC XBRL company facts. | Error rate < 1% to move `statements` to Tauric (Phase D). Otherwise FMP stays. |
| **E4 Calendar, analyst and rates coverage** | Next earnings date; analyst targets; T-bill series | Earnings: compare the Tauric date with the FMP calendar and, after the fact, with the actual report date. Analyst: count non-null targets. Rates: does a 3-month T-bill key resolve? | Earnings dates correct ≥ 98% after the fact; targets present ≥ 95% of the S&P 500; a T-bill key exists. If not, `rates_tbill` drops Tauric. |
| **E5 News relevance** | Search by name vs symbol | 40 tickers, including collision-prone ones (LH, A, F, T, C, ON, ALL, KEY, LOW, IT): precision@8 of `query=name` against `symbol=`, judged by whether the article names the company. An LLM judge with a fixed rubric is allowed, and 10% are spot-checked by hand. | Name search precision ≥ 0.9 and ≥ the symbol search on every collision ticker. This makes the "no symbol-only news" rule permanent. |
| **E6 Compute parity** | The port vs TradingAgents | Already covered by the Task 5/6 parity tests. Extend nightly to 20 tickers × 3 windows using freshly captured TradingAgents outputs. | Exact at the stated rounding; any difference fails CI. |
| **E7 Routing robustness** | Behaviour when something fails | Offline fault injection on each capability: 429, 403 quota, 409 ambiguous, 503, timeout, an empty body, an empty last bar. | Never crashes; always falls back with a note; never returns a silent empty; behaviour with no Tauric key is identical (covered by Tasks 2–3). |
| **E8 Workflow replay** | `/swing` end to end | `workflow_replay.py` golden with the new step 6 and the `--deep` contract. | Green in CI. |
| **E9 Agent output quality (`--deep`)** | The ported methods | 10 recorded candidate sets, including adversarial ones: provisional last bar, ambiguous ticker, earnings inside the hold, regime restrictive. Grade with a rubric. | 100% of figures cited as `report#field`; news queries by name; no gate lifted; € after every $; disagreements reconciled and named. |
| **E11 Event-odds quality** (Polymarket vs Kalshi) | Calibration, agreement and liquidity | Neither public search keeps usable history, so take **daily snapshots from now on** with the scheduled eval, for every configured topic. When markets resolve, compute the Brier score per source and category from the snapshots taken 7 and 1 days before resolution. For `fed_decision`, compare both sources with the probability implied by fed funds futures (ZQ, via Tauric futures quotes; the derivation is documented in the eval). Log price gaps between the two sources on matched questions. | After at least 20 resolved markets per category: a source stays in a topic only if its Brier score is ≤ 0.20 and (for Fed) within 10 percentage points of the futures-implied probability ≥ 90% of the time. Set `min_volume_usd` per topic at the level below which Brier scores get clearly worse. Until there is enough history, reports carry "odds not yet evaluated". |
| **E10 Decision value** (slow) | Does the richer table pick better trades? | Log every step-6 table. After 5 and 15 sessions, use `signal-postmortem` to compare forward return and max adverse move by rank, with and without the new columns (ranking by reward:risk only vs reward:risk plus Calmar, correlation and catalyst flags). | Review after 8–12 weeks (≥ 40 candidates). Keep the columns that improve hit rate or adverse move; drop the rest. |
