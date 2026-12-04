# Handout: porting TradingAgents into claude-trading-skills

For the Claude session that implements the port. Read this first, then the implementation plan:
[`2026-12-04-tauric-port-and-routing.md`](2026-12-04-tauric-port-and-routing.md).
The handout gives the context and decisions; the plan gives the tasks, interfaces and tests.

## 1. Decisions (made by the user, 2026-12-04)

1. **Port, don't wire.** Everything useful from TradingAgents moves into claude-trading-skills as Python:
   - the Tauric data source
   - the risk, statistics and indicator maths
   - the swing research methods, as agents and rules

   The TradingAgents MCP server is **not** a runtime dependency. It is used only to build reference outputs for the parity tests (appendix A).
2. **Route each capability to the better source.** Existing FMP usage is challenged, not assumed. Routes marked "Tauric first" in the plan are provisional until evals E1–E4 confirm them.
3. **Prices have a purpose:**
   - Levels, stops, patterns and volume use split-only prices (Alpaca, then FMP).
   - Returns, volatility, VaR, beta and correlation use dividend-adjusted prices (Tauric, then FMP `adjClose`).
4. **News is searched by company name, never by ticker alone.** The code must not offer a symbol-only news call (section 4, lesson 4).
5. **Event odds from Polymarket and Kalshi** (Task 10):
   - Context for market regime and the holding period only. They never feed a gate or a position size.
   - Both sources are shown side by side; neither is a fallback for the other.
6. **`/swing --deep`** runs ported Quant and Risk agents for each candidate, capped at 5. By default, `/swing` adds only the script-computed metric columns.
7. **Gates beat research.** No research output can turn REVIEW_REQUIRED into GO, and the "user picks" stop in step 6 stays.
8. **EUR display.** Every USD amount in a human-readable report is followed by its EUR value, `$182.40 (€168.30)`, via `_fx.py`. Sizing maths stays in USD.
9. **Evals** E1–E11 (end of the plan) decide the routes and keep checking them.
10. **Execution:** development happens in a separate session, on a feature branch, with subagent-driven development recommended.

## 2. Still open: ask the user, don't decide

- **Before the evals run:** use "Tauric first" as the default, or keep FMP first until E1–E4 pass? This is a one-line change to `DEFAULT_ROUTES`. The plan's default is Tauric first for quotes, the next earnings date, analyst data, ownership and `bars_returns`.
- **CI secret:** may `TAURIC_API_KEY` be stored as a GitHub Actions secret for the weekly canary and evals? Until yes, the live jobs are skipped.
- **`--deep`:** a flag (the plan's choice) or on by default?
- **Journal:** should `--deep` output be attached to the thesis in `trader-memory-core`?
- **Kalshi:** Task 10 Step 0 confirms the series tickers and the base URL against the live API. Show the user the confirmed `topics.yaml` before relying on it.

## 3. The two systems, compared

**`/swing` (this repo)** turns a market screen into sized orders:
- Defined in `commands/swing.md` and `workflows/swing-opportunity-daily.yaml`.
- Runs Python skills with data from Alpaca and FMP (and yfinance for EU names).
- Passes through gates: regime, circuit breaker, chart check, discipline gate.
- Ends in Trade Republic orders that the user places manually.

**TradingAgents research** found and stress-tested candidates in one sector:
- It used its MCP tools, independent Quant and Risk subagents, and a result id on every figure.
- It does not size, journal or place trades.

| Dimension | `/swing` today | TradingAgents run | After the port |
|---|---|---|---|
| Universe | Fresh S&P 500 VCP screen | Hand-picked lists, which missed LH | Unchanged `/swing` screen, plus an optional GICS sector filter |
| Chart check | Weekly (`technical-analyst`) | Daily only | Weekly kept; daily indicators with dated crossings added |
| Catalyst check | News for gaps and 2%+ days; earnings in the hold | Earnings dates, policy and legal news, partial | `catalysts.py`: every 2%+ day searched by company name, with publication dates |
| Risk measures | Stop distance, reward:risk | Vol (20-day and 1-year), drawdown and recovery, VaR/ES, Sortino, Calmar, beta ± SE | All of these in `swing-candidate-metrics` |
| Comparison table | RS vs SPY, breakout volume, regime fit, overlap with holdings (asked for but not computed in code) | Reward:risk, Calmar, correlation between candidates | Everything computed, with correlation including holdings, and € |
| Event risk | Earnings only | Fed and policy news (one source) | Plus Polymarket and Kalshi odds for events inside the hold |
| Fundamentals | None in the swing path | Balance sheet, analyst targets | Analyst target headroom (balance sheet in `--deep`) |
| Independence | One agent in sequence | Separate Quant and Risk agents, reconciled | `--deep` agents |
| Provenance | Report files | Result ids | `report#field` citations |
| Gates, sizing, journal, orders | Yes | No | Unchanged; `/swing` owns them |

## 4. Lessons from the healthcare research run (2026-12-03)

1. **A hand-picked universe misses names.** About 20 large caps missed LH, the strongest breakout; a second pass over 51 more found BDX and REGN. Never stand in for a screen with judgement.
2. **A subagent without context mis-ranks.** One agent ranked ABBV from returns alone, ignoring an existing technical analysis that showed the best reward:risk. Brief agents with the earlier conclusions they need, not only with ids.
3. **Data gaps happen and must be stated:**
   - One name's last bar came back empty.
   - The last three sessions are often marked provisional.
   - No Treasury-bill series was available, so Sortino used an assumed rate and comparisons used Calmar.
4. **Ticker collisions in news.**
   - A news search for `LH` (Labcorp) returned Lufthansa articles (LH is Lufthansa's airline code). `XNYS:LH` did **not** fix it.
   - A search by company name returned 8 of 8 relevant articles, including a real risk (a Medicare lab-fee change) that the ticker search had hidden.
   - So "no catalyst found" from ticker searches is unreliable.
5. **Pullbacks and breakouts need different exits.**
   - Pullbacks have a nearby stop and target.
   - Breakouts at a new high have no overhead resistance; analyst targets served as the ceiling check.
   - A stock already at its average analyst target, with its stop far below, ranked out despite the best momentum.
6. **Check id mapping.** Before computing on another agent's results, check that each price series' last close matches its ticker.
7. **The research run skipped the regime check.** SPY was 11.5% off its peak, with 20-day volatility double the 1-year level, which `/swing` would have flagged.

## 5. Facts the implementer needs

### 5.1 claude-trading-skills data layer

- **Generated, vendored clients.**
  - `scripts/fmp_client/` (templates plus `registry.py`) feeds `scripts/generate_fmp_client.py`.
  - It writes `fmp_client.py`, `_fmp_compat.py`, `_alpaca_data.py` and `tests/test_alpaca_data_contract.py` into 17 skills.
  - `--check` is the drift gate, run in pre-commit (`fmp-client-drift`) and CI.
  - New Tauric and routing modules go through this generator (Tasks 1–3).
- **Other shared modules follow the copy-and-check pattern:** `scripts/fx/fx.py` with `scripts/sync_fx.py` and `consumers.txt`; `scripts/market_calendar/` with its generator. The new `_riskstats.py`, `_indicators.py` and `_event_odds.py` copy this pattern.
- **Alpaca is already the default** for US daily bars and quotes (`MARKET_DATA_SOURCE=fmp` disables it). FMP and yfinance are the fallbacks.
  - In the core template, `_alpaca_history()` is around line 440 and `get_historical_prices` around lines 462/490.
  - Family A quotes are in `extensions/family_a_quote.py.tmpl`.
  - The specials (canslim, macro, market_top, garp) have their own call sites.
- **FMP conventions:**
  - Stable endpoints first, then v3. v3 was retired on 2025-08-31.
  - 0.3 seconds between requests; on a 429, sleep 60 seconds and retry once.
  - An endpoint is disabled after 3 failures.
  - The key goes in the `apikey` header and is redacted from output.
  - Provider contracts are in `config/provider-contracts/fmp/`, checked by `check_provider_contracts.py`, with a weekly canary workflow.
- **Tests:**
  - Each skill has its own tests in `skills/<s>/scripts/tests/`, plus repo-level tests in `scripts/tests/`.
  - The root `conftest.py` forces `MARKET_DATA_SOURCE=fmp` (add clearing `TAURIC_API_KEY`).
  - Coverage: 70% default; 85% for position-sizer, trader-memory-core and drawdown-circuit-breaker.
  - Workflow replay goldens are in `examples/workflows/<wf>/`.
- **Python and style:**
  - Python ≥ 3.11 in CI, but vendored and packaged code must be **3.9-compatible** (ruff targets py39), stdlib only.
  - ruff with line length 100, codespell, bandit, detect-secrets.
- **Checks before a PR:** the full list in `.github/pull_request_template.md`, including the 17-skill `package_skills.py --check`, `validate_skills_index.py --strict-workflows --strict-metadata`, `generate_catalog_from_index.py --check` and `workflow_replay.py check`.
- **Metadata:**
  - `skills-index.yaml` `integrations[]`; the API matrix comes from `generate_catalog_from_index.py`.
  - The paid ids are hard-coded around line 234; add `tauric`.
  - Add `polymarket` and `kalshi` as free integrations.
- **Already in the repo, useful later (Phase D merge):**
  - correlation and beta: `pair-trade-screener/scripts/find_pairs.py`
  - drawdown: `crypto-regime-analyzer`, `residual-edge-analyzer`
  - ATR: `parabolic-short-trade-planner`, `vcp-screener`
  - relative strength: `vcp-screener`, `canslim-screener`

  There is no VaR, ES or Sortino anywhere.
- **Agents:** `agents/*.md` with frontmatter `name`, `description`, `model: sonnet`, `color`.

### 5.2 Tauric API (from TradingAgents `src/data/tauric/`, Apache-2.0)

- **Base URL and auth:**
  - Base URL `https://api.tauric.ai`; header `Authorization: Bearer <TAURIC_API_KEY>`.
  - Key file fallback: `$TRADINGAGENTS_HOME/credentials.json` or `~/.tauric/tradingagents/credentials.json`, field `"tauric"`.
- **Requests:** 30-second timeout; no retries in TradingAgents; the OpenAPI spec is pinned in `src/data/tauric/openapi.json` (v1.3.0, 55 paths).
- **Errors:**
  - Envelope: `{error:{type, code, message, retry: later|never|change_request, …}}`, with a `Retry-After` header.
  - Mapping order: ≥500 → unavailable; quota_exhausted → quota; rate_limit/429 → rate_limited; auth codes and 401/403 → rejected; not_registered/not_supported/insufficient_history → unsupported; 400/422 → invalid; not_found/gone/delisted and 404/410 → no_data; 409 `ambiguous_instrument` lists candidates.
- **Daily bars:**
  - Endpoint: `GET /v1/securities/{symbol}/history?interval=1d&start&end`.
  - At most one year per call; page back with `coverage.continue_end`.
  - Bars carry `status: settled|unsettled` (provisional).
  - `coverage.missing[]` and `complete_reason` describe gaps.
  - The basis is always `split_dividend_adjusted`; **there is no parameter to change it.**
- **Other endpoints used by the plan:**
  - Quotes: `POST /v1/quotes` (up to 50, `{instruments:[…]}`).
  - Per-ticker data: `GET /v1/securities/{s}/calendar`, `/analyst`, `/profile`, `/insider-transactions`, `/institutional-holders`, `/corporate-actions`.
  - News: `GET /v1/news/search?q=…` (filters: start, end, topic, event_type, sentiment, impact; cursor `after`).
  - Series: `GET /v1/series?q`, `/v1/series/{key}/observations`.
  - Rates: `GET /v1/markets/rates/yield-curve`.
- **Coverage:** US-listed securities, plus futures, FX, crypto and series. **No EU stocks.** Yahoo/yfinance stays the EU source.
- **There are no TradingAgents tests.** Parity is checked against its compiled compute code (appendix A).

### 5.3 Polymarket and Kalshi

- **Polymarket:** `GET https://gamma-api.polymarket.com/public-search?q=…&limit_per_type=…`, no key.
  - Drop closed, archived, inactive and expired markets.
  - `outcomes` and `outcomePrices` are JSON-encoded string lists.
  - Read `volumeNum`, `endDate`, `oneWeekPriceChange` and `description`.
- **Kalshi:** public market data, no key; prices in cents.
  - **Not verified from here:** the base URL and the series tickers per topic. Confirm them in Task 10 Step 0.

## 6. Prerequisites for the development session

- **Environment variables:**
  - `TAURIC_API_KEY`
  - `FMP_API_KEY`
  - optionally `ALPACA_API_KEY` and `ALPACA_SECRET_KEY`

  Unit tests need none of them.
- **Python:** 3.11, set up with `uv sync --extra dev`. Node is needed only for appendix A.
- **TradingAgents built once**, for the reference outputs: `npm ci && npm run build` in `C:\Users\LukaEngels\private\TradingAgents`. This produces `dist/compute/*.js`.
- **Branch:** work on a feature branch, e.g. `feat/tauric-port`, never on `main`.
- **Commits:** follow the repo's conventional-commit style.
- **Privacy:**
  - `state/` is personal and gitignored. Tests and docs use made-up holdings, never real ones.
  - Never print or commit keys.

## Appendix A: reference-output script (TradingAgents oracle)

This script produces the expected values for the parity tests in Tasks 5 and 6. It was smoke-tested on synthetic bars on 2026-12-04, against TradingAgents' current `dist/`.

```js
// Reference outputs from TradingAgents' compiled compute code (Apache-2.0).
// usage: node tradingagents_oracle.mjs <TradingAgents repo> <bars.json> <bench.json> <from YYYY-MM-DD> <out.json>
// bars.json / bench.json: {"dates":[...],"highs":[...],"lows":[...],"closes":[...]} oldest first
import fs from "node:fs";
import { pathToFileURL } from "node:url";
const [repo, barsPath, benchPath, fromDate, out] = process.argv.slice(2);
const load = (p) => import(pathToFileURL(`${repo}/dist/compute/${p}.js`).href);
const { riskOf, relativeOf } = await load("risk");
const { indicatorsOf } = await load("indicators");
const { correlate } = await load("correlation");
const bars = JSON.parse(fs.readFileSync(barsPath, "utf8"));
const bench = JSON.parse(fs.readFileSync(benchPath, "utf8"));
const s = (b, label) => ({ label, dates: b.dates, values: b.closes, perYear: 252 });
const from = bars.dates.findIndex((d) => d >= fromDate);
const ind = (reqs) => indicatorsOf(bars, reqs, from);
const a = ind([{ name: "sma", periods: [20, 50] }, { name: "ema" }, { name: "rsi" }, { name: "macd" }, { name: "bollinger" }]);
const b = ind([{ name: "atr" }, { name: "adx" }, { name: "stochastic" }, { name: "roc" }]);
const result = {
  risk: riskOf(s(bars, "A")),
  risk_rf45: riskOf(s(bars, "A"), 4.5),
  relative: relativeOf(s(bars, "A"), s(bench, "SPY")),
  correlation: correlate([s(bars, "A"), s(bench, "SPY")], "returns"),
  indicators: { columns: { ...a.columns, ...b.columns }, results: [...a.results, ...b.results] },
};
fs.writeFileSync(out, JSON.stringify(result, null, 1));
console.log("wrote", out);
```

**Output keys** (from the smoke test):
- `risk`: label, from, to, last_close, returns, windows[], …
- Indicator columns: `sma_20, sma_50, ema_20, rsi_14, macd_12_26_9, macd_signal_12_26_9, macd_histogram_12_26_9, bb_upper_20, bb_middle_20, bb_lower_20, bb_percent_b_20, bb_bandwidth_20, atr_14, adx_14, plus_di_14, minus_di_14, stoch_k_14_3, stoch_d_14_3, roc_20`
- `relative`: asset, benchmark, from, to, returns, beta, beta_se, correlation, r_squared, alpha_pct, tracking_error_pct, …

**Note:** `indicatorsOf` takes `from` as an index, not a date. The script converts the date to an index.
