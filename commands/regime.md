---
description: Daily market regime check (breadth, uptrend, top risk → exposure posture)
argument-hint: "[--full (kept for compatibility; all inputs run by default)]"
---

# Market Regime Daily

Run the `market-regime-daily` workflow. The canonical definition is `workflows/market-regime-daily.yaml` — read it first and follow its steps, decision gates, and manual_review items exactly.

Steps (in order, invoke each skill via the Skill tool). Steps 1-3 and 9 are the workflow's steps; 4-8 are extra inputs for the exposure decision and run every time:
1. `market-breadth-analyzer`
2. `uptrend-analyzer`
3. `market-top-detector` (optional in the workflow — run it by default)
4. `macro-regime-detector` (big-picture 1-2 year regime; always run, it is a critical exposure-coach input)
5. `ftd-detector` (follow-through day: is a market bottom confirmed?)
6. `theme-detector` (market themes; needs `finvizfinance` from its requirements.txt). Pass the dated `theme_detector_YYYY-MM-DD_HHMMSS.json`, never `theme_detector_history.json`
7. `sector-analyst`: run `python3 skills/sector-analyst/scripts/analyze_sector_rotation.py --json --markdown-out reports/sector_rotation_<YYYY-MM-DD_HHMMSS>.md > reports/sector_rotation_<YYYY-MM-DD_HHMMSS>.json` (free CSV, no screenshots needed; one run writes the JSON for exposure-coach and a readable `.md` with the sector ranking, same timestamp)
8. Big-investor flows from the SEC 13F ZIPs in `data/sec-13f/`: run `python3 skills/institutional-flow-tracker/scripts/sec_13f_flows.py --output-dir reports/`. It reuses `reports/institutional_13f_flows_<quarter>.json` while the ZIPs are unchanged (fast); a new pair of ZIPs takes a few minutes to process. If fewer than two ZIPs are present, skip it and say so.
9. `exposure-coach` — pass every report from steps 1-8 (`--breadth --uptrend --top-risk --regime --ftd --theme --sector --institutional`) and produce the exposure decision. Then check `inputs_provided` / `inputs_missing` in its JSON and name any input that is still missing and why.

If a step fails, continue with the others and list it as a data gap. `--full` is still accepted but adds nothing: every input runs by default.

SEC 13F data check (big-investor flows; manual download, see `data/sec-13f/README.md`):
- Find the newest 3-month window that has ended before today. Windows end on the last day of February, May, August and November; the file is named `01<mon><yyyy>-<dd><mon><yyyy>_form13f.zip`, e.g. `01sep2026-30nov2026_form13f.zip`.
- If that ZIP is already in `data/sec-13f/`, say nothing.
- Otherwise fetch https://www.sec.gov/data-research/sec-markets-data/form-13f-data-sets and look for that file. If it is listed, ask the user to download it (give the direct link) and save it unchanged in `data/sec-13f/`, keeping the two newest ZIPs. If it is not listed yet, say nothing.

Save reports to `reports/`. End with a short summary:
- Exposure decision: **allow / restrict / cash-priority** (posture, not a buy/sell signal)
- The 2–3 numbers that drove it, and the confidence level with the number of inputs used (of 8)
- Next step: on `allow`, suggest `/swing`; otherwise say no new swing risk today
- Reports: one line per report from this run, with the `.md` and `.html` links side by side as clickable local paths, e.g. `Uptrend: [md](reports/uptrend_analysis_<ts>.md) · [html](reports/uptrend_analysis_<ts>.html)`. The HTML versions (market_breadth, uptrend_analysis) explain every metric in plain language ("What it measures" / "Today"). Never replace a link with a note like "HTML version alongside"; a report with no HTML gets only its `.md` link. Sector rotation gets its `.md` link (never only the JSON)
