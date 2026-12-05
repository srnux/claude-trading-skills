# Data-source evals

The eval runner (`scripts/evals/data_source_eval.py`) checks, with live data, whether the market
data sources the repo relies on are good enough. Its verdicts decide the order of the routing
chains (which source is asked first for prices, quotes, earnings dates and so on). Plan and
decisions: [`docs/plans/2026-12-04-data-source-evals.md`](../plans/2026-12-04-data-source-evals.md).

The three sources are Tauric, Alpaca and FMP. Keys come from the environment, as the clients
already read them, and are never printed. A source without a key is reported as "not configured"
and its comparisons are skipped, never failed. Evals run by hand and never in CI; only the unit
tests in `scripts/tests/test_eval_*.py` run there, and they use fakes (no network).

## How to read a report

Every run writes `reports/data_source_eval_<id>_<date>.md` and `.json`. Each metric row has a
plain-language meaning next to the number. Each verdict line says PASS, FAIL or NOT CHECKED and
what it decides. NOT CHECKED means the run had too little data or ran out of calls. It is never a
pass. USD amounts are followed by their EUR value; ratios, bp (1 bp = 0.01%) and counts are not.

When Tauric answers that it does not have something (error kind `unsupported`, `invalid` or
`no_data`, or an empty news result), E4 and E5 count that item as a miss against Tauric: a missing
target or date, a news precision of 0. A temporary failure (outage, rate limit, quota, key problem)
says nothing about coverage, so that item stays NOT CHECKED.

## The call budget

Every live run has `--max-calls` (default 600). When it is reached the run stops cleanly and the
report lists what was not checked. The budget is approximate: it counts one unit per client
method call, and a method that pages through several requests internally still counts as 1. Use
it as a safety stop, not as an exact bill.

## E1 - daily prices: do Tauric and Alpaca agree with a reference?

- Measures: daily close and volume for the S&P 500 health care names plus SPY over about a
  year, compared with a reference source. Typical gap in bp, how often the gap is large, how often
  volume differs by more than 5%.
- Reference: `e1.reference` in the config, `yfinance` (default in the config, free, no key) or
  `fmp` (needs an FMP plan that serves historical EOD per symbol; a plan without it answers
  HTTP 402 for most symbols). Tauric is compared with the reference's dividend-adjusted close,
  Alpaca with its split-adjusted close.
- Command: `uv run python scripts/evals/data_source_eval.py e1` (`--symbols A,B` to override).
- `e1.exclude` drops symbols the reference has no history for (TECH: Yahoo serves 1 day).
- Keys: Tauric; Alpaca is compared when configured; FMP only when it is the reference.
- Calls: roughly a few per symbol, so a few hundred.
- Decides: whether Tauric may be the first source for daily bars used for returns.
- Rules that keep it honest: every reference day the other source lacks counts as missing (only 5
  sessions at either window edge are excused); a symbol whose compared days are under 90% of the
  reference days is NOT CHECKED ("short history"); smaller gaps stay compared and fail the verdict
  through the missing-share limit (0.2%); a reference answer not stamped with the reference's own
  `dataSource` is NOT CHECKED ("<ref> reference not from <ref>"); fewer than `e1.min_symbols` (10)
  symbols is a smoke run with every verdict NOT CHECKED.
- Rerun: after a provider change, or about quarterly.

## E2 - quote freshness (snapshot mode, then scoring)

- Measures: whether Tauric's live quote is as close to the real latest trade as the Alpaca route,
  and whether Tauric's own "stale" flag is right. Needs many snapshots, because a single moment
  proves nothing.
- Capture: `snapshot --what quotes` (see the schedule below). It saves one line per symbol with
  the Alpaca latest trade, the raw Tauric quote and the Alpaca route price.
- Score: `uv run python scripts/evals/data_source_eval.py e2-score`
  (`--glob 'evals-data/snapshots/quotes/*.jsonl'` by default).
- Keys: Tauric and Alpaca (the latest trade is the reference price).
- Calls: about 3 per snapshot (one trade call, one Tauric call per 50 symbols, one Alpaca call).
- Decides: whether Tauric stays first in the `quotes` chain. Rule (plan decision D2): Tauric's
  median price error is no larger than the Alpaca route's, and its stale flag is right on at
  least 99% of regular-session lines.
- Needs a configured symbol list (none gives "no symbol list configured") and at least 5 distinct regular-session days, and on each counted day every configured symbol
  must have a usable line. Fewer days gives "need 5 sessions"; missing symbols give "incomplete
  coverage". Both are NOT CHECKED, not a pass.
- A regular-session line with a trade price but no usable Tauric price, time or stale flag
  (`stale: null` included) is a Tauric failure, not a skipped line. It counts as an error in the
  stale-flag share and lowers `tauric_coverage_share`; below 99% the result is a FAIL ("Tauric
  quote missing on X% of snapshots"). Lines with no trade price cannot be scored for either
  source; more than 1% of them gives NOT CHECKED ("reference price missing").
- A failed trade call or Tauric batch is written as a `note` on the affected lines and warned on
  stderr. The `snapshot` command exits 1 when no line has a trade price, or when odds were
  requested and none was captured.
- Only regular-session lines (weekdays 09:30-16:00 New York) are scored. A market holiday is
  detected when the newest Alpaca trade is more than 12 hours old, and those lines count as closed.
- Rerun: keep the schedule running for a week or more, score, then again after provider changes.

## E4 - coverage: earnings dates, analyst targets, T-bill series

- Measures: for earnings, how often Tauric and FMP give the same next date; for analyst targets,
  the share of a fixed 100-name sample that gets an average price target; for rates, whether a
  3-month T-bill series exists (key or name says 3-month and bill) and its newest value is under 45 days old.
- Commands: `e4` (capture, stores its predictions in the JSON report), later `e4-score` once the
  predicted dates have passed (it compares predictions with the dates companies really reported).
- Keys: Tauric, FMP (needed to score).
- Calls: a few hundred (100 analyst lookups plus the earnings and series calls).
- Decides: whether Tauric keeps its place in the `earnings_next`, `analyst` and `rates_tbill`
  chains.
- Earnings scoring caveats:
  - A date that was revised between runs scores the earlier prediction as wrong. That is
    intended: a date that moves was not a reliable date.
  - At least 30 predictions must be scored, and any unresolved past date blocks a pass.
- The T-bill caveat: the only Tauric 3-month T-bill series found by the live probe on 2026-12-04
  is a monthly average, `series:us.treasury.bill_discount_rate.3m.monthly_avg`, whose last value
  was 2026-09. It passes "a key exists" but is coarse as a daily risk-free rate. Read the pass
  with that in mind before using it as one.
- Rerun: `e4` weekly or when earnings season starts; `e4-score` a few weeks after.

## E5 - news: company name versus bare ticker

- Measures: how many news results actually mention the company, when searched by company name,
  compared with searching the bare ticker. Tickers like `A`, `F`, `T`, `ON`, `ALL` are the hard
  cases.
- Command: `e5`. It also writes a judging sheet (a fixed-seed 10% sample) so a person or an LLM
  can spot-check the automatic relevance rule.
- Keys: Tauric.
- Calls: about two per configured ticker (name search and ticker search), roughly 80.
- Decides: whether the repo keeps its rule never to search news by a bare ticker. Only this eval's
  comparison arm sends a bare ticker.
- Rerun: when the news provider changes.

## E11 - prediction-market odds (capture only)

- `snapshot --what odds` saves one line per outcome of each market per topic, so a binary
  market gives a "Yes" line and a "No" line, each with its own price. Fields: topic, source,
  question, rules (the resolution wording), outcome, price, volume, close time, illiquid flag,
  url, fetched_at and `market_key` (`source|url|question`, an empty
  part written as nothing; the url alone is shared by every strike of a Polymarket event or Kalshi
  series, and `(url, question)` is what the odds fetch dedupes on; scoring groups a market's
  outcome lines by it). Every snapshot line, quotes and odds, carries `"v": 1`. A topic whose source could not be reached gets
  one line with `unavailable: true`. Scoring (Brier score, comparison with ZQ futures) is not in
  this runner, because it needs resolved markets, which takes months.
- Keys: none (public APIs). Calls: one budget unit per topic.

## Snapshot schedule (Windows Task Scheduler)

Snapshots stay local, under `evals-data/snapshots/` (git-ignored; `--out-dir` changes it). A
GitHub schedule only runs from `main` and its artifacts expire, so that move is a later decision.

Times (local, plan decision D4): odds daily at 22:30; quotes every 30 minutes on weekdays from
15:00 to 22:30. Quotes taken outside the regular session are saved as closed and ignored by the
score, so the wide window is harmless.

Register (run yourself; the helper takes the repo path as an argument):

    powershell -ExecutionPolicy Bypass -File scripts/evals/register_snapshot_tasks.ps1 -RepoPath <repo>

It creates `TradingSkills-EvalSnapshot-Quotes` and `TradingSkills-EvalSnapshot-Odds`. Each runs
`uv run --project <repo> python scripts/evals/data_source_eval.py snapshot --what <kind>` with the
repo as working directory, so the API keys must be set as user environment variables. Remove both
tasks with the same command plus `-Unregister`.

## Not in this runner

E3, E6 to E10, scoring of E11 (Brier, ZQ futures) and anything else from the plan's longer list are
not implemented here; see the plan for what they would need.
