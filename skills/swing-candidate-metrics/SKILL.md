---
name: swing-candidate-metrics
description: Compute decision metrics for swing-trade candidates — relative strength vs SPY (3m/6m), breakout volume ratio, ATR, volatility, VaR/ES, max drawdown, Calmar, beta, expected move over the hold period, next earnings date inside the hold, analyst target headroom, correlation with current holdings, and prediction-market events in the hold window — with every USD amount also in EUR. Use when ranking or validating swing candidates (for example step 6 of /swing), when asked "how risky is this setup", "does earnings fall in my hold", "how correlated is it with what I own", or for a citable metrics table before sizing.
---

# Swing Candidate Metrics

## Overview

Turn a short list of swing candidates into one citable table of figures. Each figure comes
from script output, never from mental arithmetic, so later steps cite it as
`reports/swing_metrics_<stamp>.json#<TICKER>.<field>` (for example `#LH.var95`).

Price basis follows the routing plan: breakout volume, ATR and the last close use the
`levels` bar chain (split-only prices that match the broker); returns, volatility, VaR,
beta and correlation use the `returns` chain (dividend-adjusted). Provisional or empty
sessions are left out and listed in `provisional_dates`. Before 16:00 New York time a US
bar dated today is the unfinished session (partial volume, latest trade as close): it is
left out the same way, with a route note, so a run during US hours measures the last full day.

## When to Use

- Step 6 of the swing workflow, after candidates passed the screen and plan checks.
- When a candidate must be compared with the others on risk, not only on momentum.
- Before sizing, to check whether earnings fall inside the hold period.
- To see how much a candidate moves with the holdings already in the portfolio.

## Prerequisites

- `FMP_API_KEY` or `ALPACA_API_KEY` + `ALPACA_SECRET_KEY` (at least one).
- Optional `TAURIC_API_KEY`: next earnings date, analyst targets and dividend-adjusted bars.
  Without it the analyst fields fall back to FMP or stay null with a note; the run still
  exits 0.
- Optional `yfinance`: needed only for non-US holdings (`.DE`, `.CO`) in the correlation.
- Event odds use the public Polymarket and Kalshi APIs (no key). Context only.

## Workflow

1. Collect the candidate tickers and the planned hold period in sessions. Candidates must be
   US-listed (the swing screen is US-only): the script rejects `.DE`, `.CO` and other non-US
   symbols with a stderr message and a report note, and exits 1 if no US candidate remains.
   Non-US symbols are fine as holdings; they only join the correlation.
2. Run the script (default portfolio `state/portfolio.md`, default output `reports/`):

   ```bash
   python3 skills/swing-candidate-metrics/scripts/metrics.py \
     --tickers LH:25 BDX ABBV --hold-days 15 \
     --portfolio state/portfolio.md --output-dir reports/
   ```

   `TICKER:SESSIONS` gives one ticker its own hold (here LH 25 sessions); the others use
   `--hold-days`.

   Options: `--eurusd 1.08` pins the EUR rate, `--no-eur` shows USD only, `--no-events`
   skips the event odds.
3. Read the Markdown report and present the three tables (price and momentum, risk,
   earnings and targets), the correlation matrix and the "Market events in hold" table
   (the 3 most traded liquid markets per topic; the JSON's `market_events` keeps every market).
   Write every ticker as `TICKER (Company Name)` and every USD amount with its EUR value.
4. Flag, citing the JSON field:
   - `earnings_in_hold: true` — the earnings report falls inside the hold.
   - `target_headroom_pct` small or negative — the analyst target is a ceiling.
   - `atr_pct` large relative to the planned stop distance — the stop sits inside the noise.
   - correlation above 0.7 with a holding — the trade adds to an existing bet.
5. Read `route_notes` before trusting a figure: they say which sources failed and why.
   Never present a null field as zero.
6. Treat the event odds as context only. They never change a gate, a verdict or a size.

## Output Format

`reports/swing_metrics_<YYYY-MM-DD_HHMMSS>.json`, keyed by ticker, each with the fields in
`references/columns.md`, plus top-level blocks:

- `correlation` — labels (candidates first, then holdings), matrix, observations, notes.
- `market_events` — prediction-market odds resolving inside the hold window (context only).
- `fx` — the EUR/USD rate used (resolved once per run) or null.
- `meta` — run time, hold period, benchmark, mapped holdings, notes.

The Markdown twin `reports/swing_metrics_<…>.md` shows every USD amount as
`$182.40 (€168.30)` and ends with a plain-language glossary of the columns.

## Resources

- `scripts/metrics.py` — the CLI and the metric computations.
- `scripts/portfolio_reader.py` — maps Trade Republic holdings to tradable symbols.
- `scripts/catalysts.py` — catalyst check for large recent moves (searches news by company name for large moves; at most 12 searches per ticker).
- `references/columns.md` — every JSON field, its unit, price basis and source chain.
- `references/symbol-map.md` — type rules and overrides for the portfolio mapping.
- Vendored, generated or synced (do not edit): `fmp_client.py`, `_alpaca_data.py`,
  `_tauric_data.py`, `_data_routes.py`, `_riskstats.py`, `_indicators.py`, `_fx.py`,
  `_event_odds.py`.
