---
layout: default
title: "Swing Candidate Metrics"
grand_parent: English
parent: Skill Guides
nav_order: 71
lang_peer: /ja/skills/swing-candidate-metrics/
permalink: /en/skills/swing-candidate-metrics/
generated: true
---

# Swing Candidate Metrics
{: .no_toc }

Compute decision metrics for swing-trade candidates — relative strength vs SPY (3m/6m), breakout volume ratio, ATR, volatility, VaR/ES, max drawdown, Calmar, beta, expected move over the hold period, next earnings date inside the hold, analyst target headroom, correlation with current holdings, and prediction-market events in the hold window — with every USD amount also in EUR. Use when ranking or validating swing candidates (for example step 6 of /swing), when asked "how risky is this setup", "does earnings fall in my hold", "how correlated is it with what I own", or for a citable metrics table before sizing.
{: .fs-6 .fw-300 }

<span class="badge badge-free">No API</span> <span class="badge badge-optional">FMP Optional</span>

[Download Skill Package (.skill)](https://github.com/tradermonty/claude-trading-skills/raw/main/skill-packages/swing-candidate-metrics.skill){: .btn .btn-primary .fs-5 .mb-4 .mb-md-0 .mr-2 }
[View Source on GitHub](https://github.com/tradermonty/claude-trading-skills/tree/main/skills/swing-candidate-metrics){: .btn .fs-5 .mb-4 .mb-md-0 }

<details open markdown="block">
  <summary>Table of Contents</summary>
  {: .text-delta }
- TOC
{:toc}
</details>

---

## 1. Overview

Turn a short list of swing candidates into one citable table of figures. Each figure comes
from script output, never from mental arithmetic, so later steps cite it as
`reports/swing_metrics_<stamp>.json#<TICKER>.<field>` (for example `#LH.var95`).

Price basis follows the routing plan: breakout volume, ATR and the last close use the
`levels` bar chain (split-only prices that match the broker); returns, volatility, VaR,
beta and correlation use the `returns` chain (dividend-adjusted). Provisional or empty
sessions are left out and listed in `provisional_dates`. Before 16:00 New York time a US
bar dated today is the unfinished session (partial volume, latest trade as close): it is
left out the same way, with a route note, so a run during US hours measures the last full day.

---

## 2. When to Use

- Step 6 of the swing workflow, after candidates passed the screen and plan checks.
- When a candidate must be compared with the others on risk, not only on momentum.
- Before sizing, to check whether earnings fall inside the hold period.
- To see how much a candidate moves with the holdings already in the portfolio.

---

## 3. Prerequisites

- `FMP_API_KEY` or `ALPACA_API_KEY` + `ALPACA_SECRET_KEY` (at least one).
- Optional `TAURIC_API_KEY`: next earnings date, analyst targets and dividend-adjusted bars.
  Without it the analyst fields fall back to FMP or stay null with a note; the run still
  exits 0.
- Optional `yfinance`: needed only for non-US holdings (`.DE`, `.CO`) in the correlation.
- Event odds use the public Polymarket and Kalshi APIs (no key). Context only.

---

## 4. Quick Start

```bash
python3 skills/swing-candidate-metrics/scripts/metrics.py \
     --tickers LH:25 BDX ABBV --hold-days 15 \
     --portfolio state/portfolio.md --output-dir reports/
```

---

## 5. Workflow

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

---

## 6. Resources

**References:**

- `skills/swing-candidate-metrics/references/columns.md`
- `skills/swing-candidate-metrics/references/symbol-map.md`

**Scripts:**

- `skills/swing-candidate-metrics/scripts/_alpaca_data.py`
- `skills/swing-candidate-metrics/scripts/_data_routes.py`
- `skills/swing-candidate-metrics/scripts/_event_odds.py`
- `skills/swing-candidate-metrics/scripts/_fx.py`
- `skills/swing-candidate-metrics/scripts/_indicators.py`
- `skills/swing-candidate-metrics/scripts/_riskstats.py`
- `skills/swing-candidate-metrics/scripts/_tauric_data.py`
- `skills/swing-candidate-metrics/scripts/catalysts.py`
- `skills/swing-candidate-metrics/scripts/fmp_client.py`
- `skills/swing-candidate-metrics/scripts/metrics.py`
- `skills/swing-candidate-metrics/scripts/portfolio_reader.py`
