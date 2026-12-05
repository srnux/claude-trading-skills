---
description: Swing Opportunity Daily — screen, validate, size, journal, discipline gate
argument-hint: "[--deep] [tickers]"
---

# Swing Opportunity Daily

Run the `swing-opportunity-daily` workflow. The canonical definition is `workflows/swing-opportunity-daily.yaml` — read it first and follow its steps, decision gates, and manual_review items exactly. Stop at any failed gate and say why.

Arguments: `--deep` is an optional flag (default off) that adds the Quant and Risk research in step 6. Remove it from `$ARGUMENTS`; everything left is EU/US tickers to evaluate in addition to screening, always ranked against other candidates.

Gates beat research: no metric, agent or research output can turn REVIEW_REQUIRED (or NO_GO, TRADING_HALTED, a rejected setup) into GO. Research can lower a rank, suggest a smaller size or argue for waiting; only the gates decide.

Prerequisite: check `reports/` for today's market-regime / exposure-coach output. If missing, run `/regime` first. If the decision is restrict or cash-priority, do not stop: show the warning from the workflow's `when_not_to_run` at the top of the output (breakouts fail more often, sizing ignores the exposure ceiling, losses cluster), then continue. In step 10, `pre-trade-discipline-gate` returns REVIEW_REQUIRED for every candidate until it has `regime_override_confirmed: true`: ask the user for that extra confirmation per candidate (restate the warning and suggest a smaller size), set it only for candidates they explicitly confirm, and rerun the gate. Unconfirmed candidates stay watchlist-only.

Steps (invoke each skill via the Skill tool):
1. `drawdown-circuit-breaker` using `state/theses/` — must be TRADING_ALLOWED
2. `vcp-screener` (US only) — run a fresh full-universe screen in this run, even when tickers are given. Do not reuse an earlier run from today that used a custom or partial universe
3. Optional: `stockbee-momentum-burst-screener`, `stockbee-exhaustion-hammer-screener`, `canslim-screener`, `theme-detector` — run only if the VCP list is thin
4. Build the candidate pool from three sources:
   - screener output from steps 2–3
   - tickers in `$ARGUMENTS` (e.g. AAPL, RHM.DE): they skip the screener filters but are never evaluated alone; fetch EU names' data and earnings dates via yfinance
   - active setups with a pending trigger from `state/watchlist.md`, IDEA/ENTRY_READY theses in `state/theses/`, and saved watch plans from earlier sessions (e.g. a triangle breakout waiting for a close above its ceiling)

   Names that fail the Stage 2 trend template (post-earnings bases, range or triangle breakouts below a falling 200-day MA) stay in the pool, labeled as a different setup type instead of being dropped silently
5. `technical-analyst` — weekly-chart validation of every pool candidate; reject unclear setups. Also run its Catalyst & Event Check: search news for any gap or 2%+ candle (check publication dates against the move) and flag any candidate with earnings inside the planned holding period
6. **Candidate comparison** — first run `swing-candidate-metrics` on every candidate that passed step 5 (or is one trigger away), in one call (workflow step 8, artifact `candidate_metrics`): `python3 skills/swing-candidate-metrics/scripts/metrics.py --tickers <US candidates> --hold-days <planned hold in sessions; 15 if no plan states one, and say so> --portfolio state/portfolio.md --output-dir reports/`. It writes `reports/swing_metrics_<YYYY-MM-DD_HHMMSS>.{json,md}`; it covers US-listed candidates only, so EU names get "n/a (US only)" in its columns. Read the JSON's `route_notes` and `provisional_dates` and state any data gap; a null is "not available", never zero.

   Then, before sizing anything, show a ranked table of all candidates that passed step 5 (or are one trigger away from passing): ticker, setup type, trigger status (fired / pending, with the level), reward:risk to the first target, stop distance %, relative strength vs SPY (3m and 6m), breakout volume vs 50-day average, regime fit, and overlap with open positions (same sector or factor, e.g. two mega-cap tech longs). Add the metrics columns Calmar, VaR95, beta, `sigma_hold_pct`, earnings in hold, target headroom, catalysts, and correlation with holdings (the highest one, with the holding's name); take RS vs SPY and breakout volume from the same JSON. Cite each metric as `report#field`, e.g. `reports/swing_metrics_<stamp>.json#LH.var95` (a footnote per column is enough). Every USD amount in the table is followed by EUR, from the `*_eur` fields or the JSON's `fx` rate, e.g. `$182.40 (€168.30)`. Catalysts were searched by company name; a `none` status with the note "news was not searched" means no news source was available, not "no catalyst". Prediction-market odds (`market_events`) are context only. Recommend the best one or two and say in one line why each ranks where it does. If a named ticker ranks below another candidate, say so plainly.

   **With `--deep`** (after the table, before the user picks): take the candidates that passed step 5, at most 5 (the top 5 of the table), and for each one brief the `swing-quant` and `swing-risk` agents in parallel (all briefs in one message, via the Agent tool). If the Agent tool does not offer `swing-quant` and `swing-risk`, they are not installed: tell the user to run `python3 scripts/install_claude_extras.py` and restart Claude Code, and for this run brief general-purpose agents with the contents of `agents/swing-quant.md` and `agents/swing-risk.md` as their instructions, saying so in the report. First check the Tauric key without printing it: `python3 -c "import sys; sys.path.insert(0, 'skills/swing-candidate-metrics/scripts'); import _tauric_data as t; print('tauric: configured' if t.TauricData.from_env() else 'tauric: missing')"`. Without a key `--deep` still runs. Brief each agent with the earlier conclusions it needs, not only ids: ticker and company name, setup type and trigger level, planned entry / stop / first target and hold period, the `technical-analyst` verdict and its Catalyst & Event Check for that ticker, the regime decision and circuit-breaker status, the open positions, and the paths of the metrics JSON and the screener and technical reports. The two agents work independently; reconcile them yourself and write one report per run, `reports/swing_deep_<YYYY-MM-DD_HHMMSS>.md` (local only, never published): at the top the run time, the metrics JSON it used, the regime decision, the line "Gates beat research: this report cannot turn REVIEW_REQUIRED into GO.", and, when the key check said missing, "No Tauric key: news and analyst data are missing (catalyst news was not searched; analyst targets only where `data_sources.analyst` names another source)." Then per candidate: both agents' findings side by side, every figure cited as `report#field` and every USD amount with EUR, the data gaps, the conflicts between the agents and how each was settled (where two levels conflict, use the one that two independent fetches agree on; otherwise show both and say it is unresolved), and a one-line verdict that may lower the rank, suggest a smaller size or argue for waiting, but never changes a gate. Show the reconciled summary in the reply with a link to the file.

   Carry on with sizing only for the candidates the user picks
7. `position-sizer` — account size from `state/portfolio.md`, 1% risk default
8. `breakout-trade-planner` for entry/stop/target and portfolio heat
9. `trader-memory-core` — register each surviving thesis in `state/theses/`. If `--deep` ran, attach its report to each thesis registered for a candidate it covered: `python3 skills/trader-memory-core/scripts/trader_memory_cli.py store --state-dir state/theses/ link-report <thesis_id> --skill swing-deep --file reports/swing_deep_<YYYY-MM-DD_HHMMSS>.md --date <YYYY-MM-DD>` (the CLI form of `thesis_store.link_report`)
10. `pre-trade-discipline-gate` — only GO candidates are actionable; on restrict/cash-priority days a GO requires the user's per-candidate `regime_override_confirmed: true`, and the order table must repeat the bold **WARNING**

Broker adjustments (Trade Republic):
- No OCO/bracket orders: translate any Alpaca templates into "stop-loss order + price alert at target, swap to limit when alert fires"
- 1 € per executed order: show fees as % of planned risk; flag trades where round-trip fees exceed ~3% of risk

End with a table of GO candidates: ticker, entry, stop, target, shares, risk €, fees, and the exact Trade Republic orders to place. Only the discipline gate's GO puts a candidate in this table; a favourable metrics or `--deep` finding never does. All orders are placed manually.

Then list the reports from this run, one line per report, with the `.md` and `.html` links side by side as clickable local paths, e.g. `VCP: [md](reports/<file>.md) · [html](reports/<file>.html)`. Never replace a link with a note like "HTML version alongside"; a report with no HTML gets only its `.md` link.
