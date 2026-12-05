# Swing metrics: JSON fields

Every candidate ticker is a top-level key of `reports/swing_metrics_<stamp>.json`. Cite a
figure as `<report>.json#<TICKER>.<field>`. Null means "not available" (see `route_notes`),
never zero.

## Price basis and sources

| Chain | Used for | Default source order |
|-------|----------|----------------------|
| `bars_levels` | last close, breakout volume, ATR | alpaca → fmp → tauric (split-only prices) |
| `bars_returns` | returns, volatility, VaR/ES, drawdown, beta, correlation | tauric → fmp (adjClose) → alpaca |
| `eu_bars` | non-US holdings (`.DE`, `.CO`) | yfinance |
| `earnings_next` | next earnings date | tauric → fmp → yfinance |
| `analyst` | analyst price targets | tauric → fmp (price-target consensus) |

`MARKET_DATA_ROUTES` overrides an order (for example `bars_returns=fmp`). Without an FMP key
the script keeps FMP out of the bar and quote chains.

## Per-ticker fields

| Field | Unit | Meaning |
|-------|------|---------|
| `last_close`, `last_close_eur` | USD, EUR | Last settled close as traded (levels chain). |
| `data_sources` | map | Source that answered each chain, plus `returns_price_basis`. |
| `route_notes` | list | Sources passed over and why, risk-statistic caveats, missing data. |
| `provisional_dates` | list | Sessions left out: flagged provisional by the source, or today's unfinished US session before 16:00 New York time. |
| `rs_vs_spy_3m`, `rs_vs_spy_6m` | percentage points | Return of the stock minus return of SPY over 3 and 6 calendar months. |
| `breakout_volume_ratio` | ratio | Last session's volume ÷ average volume of the 50 sessions before it (levels chain). |
| `atr14`, `atr14_eur` | USD, EUR | Wilder 14-session average true range (levels chain). |
| `atr_pct` | % | `atr14` ÷ `last_close` × 100. |
| `vol_1y` | % a year | Annualised volatility of daily returns over the fetched year. |
| `vol_20d` | % a year | Annualised volatility of the last 20 daily returns. |
| `var95`, `es95` | positive % loss (one-day, historical 95%) | Historical 95% value at risk and expected shortfall of one day, stated as positive losses (2.6 means a 2.6% one-day loss; `es95` ≥ `var95`; needs ≥ 100 returns). |
| `max_drawdown` | object | `depth` (%), `peak_date`, `trough_date`, `recovered_date`. |
| `calmar` | ratio | Annualised return ÷ max drawdown depth. |
| `beta`, `beta_se` | ratio | Beta vs SPY and its standard error (needs ≥ 60 shared returns). |
| `sigma_hold_pct` | % | `vol_1y` × √(hold days ÷ 252): a one-sigma move over the hold. |
| `next_earnings` | date | Next earnings date on or after today. |
| `earnings_in_hold` | bool | True when `next_earnings` is within the hold period (weekday sessions; exchange holidays are not removed). |
| `earnings_near_hold_end` | bool | True when earnings fall after the computed hold end but within 2 weekday sessions of it. Exchange holidays are not removed, so the real hold can run a session longer than computed; treat this as possibly in the hold. |
| `hold_days`, `hold_until` | sessions, date | The hold this ticker was measured on (its own `TICKER:SESSIONS`, else `--hold-days`) and the weekday session it ends on; `sigma_hold_pct` and the earnings flags use it. |
| `analyst_target_mean`, `analyst_target_mean_eur` | USD, EUR | Mean analyst price target. |
| `target_headroom_pct` | % | `analyst_target_mean` ÷ `last_close` − 1, × 100. |
| `company_name` | text | Company name when a source gave one (news is searched by name, never by ticker). |
| `catalysts` | list | News behind large recent moves (searched by company name; at most 12 searches per ticker, the rest listed as not searched). A move that was not searched says why: no news source, or the source failure (e.g. `tauric: invalid`). Results must be about the company: the search is filtered by the instrument tag (`security:LH`) and an article counts only when its headline or summary names the company (or shows `(LH)`, `NYSE:LH`, `$LH`). `match` is `company` (tagged with this stock alone), `roundup` (tagged with several companies; the note says how many) or `name` (named, no tag). A tagged article that never names the company is a doubtful match and is not used; each search's `dropped` counts the results set aside. |

## Top-level blocks

- `correlation`: `labels` (candidates first, then holdings), `candidates`, `holdings`,
  `matrix` (Pearson correlation of daily returns on shared dates), `observations`, `from`,
  `to`, `basis`, `notes` (series left out and why).
- `market_events`: `window` (today to the end of the hold), `events` (Polymarket and Kalshi
  odds resolving inside it, every market; each with `volume_usd` and `volume_usd_eur`, `illiquid`,
  `url`; the Markdown shows only the 3 most traded liquid markets per topic and counts the rest),
  `notes`, `context_only: true`. Never an input to a gate or a size.
- `fx`: `{eurusd, as_of, source}` or null with `--no-eur`; resolved once per run.
- `meta`: `generated_at`, `as_of`, `hold_days` / `hold_until` (the default hold), `hold_days_by_ticker`, `benchmark`, `tickers`,
  `holdings` (mapped portfolio rows), `notes`.
