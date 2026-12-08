---
layout: default
title: "Market Top Detector"
grand_parent: English
parent: Skill Guides
nav_order: 31
lang_peer: /ja/skills/market-top-detector/
permalink: /en/skills/market-top-detector/
---

# Market Top Detector
{: .no_toc }

Assesses heuristic market top risk using O'Neil Distribution Days, Minervini Leading Stock Deterioration, and Monty Defensive Sector Rotation. Generates a 0-100 composite score with risk zone classification. Use when user asks about market top risk, distribution days, defensive rotation, leadership breakdown, or whether to reduce equity exposure. Focuses on 2-8 week tactical timing signals for 10-20% corrections.
{: .fs-6 .fw-300 }

<span class="badge badge-free">No API</span>

[Download Skill Package (.skill)](https://github.com/tradermonty/claude-trading-skills/raw/main/skill-packages/market-top-detector.skill){: .btn .btn-primary .fs-5 .mb-4 .mb-md-0 .mr-2 }
[View Source on GitHub](https://github.com/tradermonty/claude-trading-skills/tree/main/skills/market-top-detector){: .btn .fs-5 .mb-4 .mb-md-0 }

<details open markdown="block">
  <summary>Table of Contents</summary>
  {: .text-delta }
- TOC
{:toc}
</details>

---

## 1. Overview

The 0-100 score is a heuristic risk score, not an estimated event probability. Risk budgets are policy heuristics. Historical vectors are retrospective illustrations. Missing evidence or weighted RMS distance above 15 yields no comparable episode. No measured point-in-time calibration results are supplied.

[Point-in-time evaluation protocol](https://github.com/tradermonty/claude-trading-skills/blob/main/skills/market-top-detector/references/point_in_time_evaluation.md)

# Market Top Detector Skill

---

## 2. When to Use

**English:**
- User asks "Is the market topping?" or "Are we near a top?"
- User notices distribution days accumulating
- User observes defensive sectors outperforming growth
- User sees leading stocks breaking down while indices hold
- User asks about reducing equity exposure timing
- User wants to assess correction risk for the next 2-8 weeks


---

## 3. Prerequisites

- **API Key:** None required
- **Python 3.9+** recommended

---

## 4. Quick Start

```bash
1. S&P 500 Breadth (200DMA above %)
   AUTO-FETCHED from TraderMonty CSV (no WebSearch needed)
   The script fetches this automatically from GitHub Pages CSV data.
   Override: --breadth-200dma [VALUE] to use a manual value instead.
   Disable: --no-auto-breadth to skip auto-fetch entirely.

2. S&P 500 Breadth (50DMA above %)
   AUTO-FETCHED from the same TraderMonty CSV (column Breadth_50_Index_Raw)
   Override: --breadth-50dma [VALUE] --breadth-50dma-date [YYYY-MM-DD]
   Disable: --no-auto-breadth (turns off both breadth fetches)
   Only search the web when the script prints "Auto-fetch 50DMA breadth: FAILED".
   Barchart and similar sites block automated fetches; do not rely on them.

3. CBOE Equity Put/Call Ratio
   AUTO-FETCHED from Cboe daily market statistics (no API key):
   https://cdn.cboe.com/data/us/options/market_statistics/daily/YYYY-MM-DD_daily_options
   The script tries the as-of date, then steps back up to 5 weekdays.
   Valid range: 0.30-1.50 (values outside are rejected)
   Override: --put-call [VALUE] --put-call-date [YYYY-MM-DD]
   Disable: --no-auto-put-call
   Only search the web when the script prints "Auto-fetch equity put/call ratio: FAILED".
   The old Cboe CSV (equitypc.csv) stopped in 2019 and YCharts refuses automated
   fetches; do not use them.

4. [OPTIONAL] VIX Term Structure
   Values: steep_contango / contango / flat / backwardation
   Primary search: "VIX VIX3M ratio term structure today"
   Fallback: "VIX futures term structure contango backwardation"
   Note: Auto-detected from FMP API if VIX3M quote available.
   CLI --vix-term overrides auto-detection.

5. [OPTIONAL] Margin Debt YoY %
   Primary search: "FINRA margin debt latest year over year percent"
   Fallback: "NYSE margin debt monthly"
   Note: Typically 1-2 months lagged. Record the reporting month.
```

---

## 5. Workflow

### Phase 1: Data Collection

The script auto-fetches items 1-3 below. Collect only the optional items 4-5 using WebSearch before running it, and use WebSearch for items 2-3 only when the script reports that their auto-fetch FAILED.
**Data Freshness Requirement:** All data must be from the most recent 3 business days. Stale data degrades analysis quality.

```
1. S&P 500 Breadth (200DMA above %)
   AUTO-FETCHED from TraderMonty CSV (no WebSearch needed)
   The script fetches this automatically from GitHub Pages CSV data.
   Override: --breadth-200dma [VALUE] to use a manual value instead.
   Disable: --no-auto-breadth to skip auto-fetch entirely.

2. S&P 500 Breadth (50DMA above %)
   AUTO-FETCHED from the same TraderMonty CSV (column Breadth_50_Index_Raw)
   Override: --breadth-50dma [VALUE] --breadth-50dma-date [YYYY-MM-DD]
   Disable: --no-auto-breadth (turns off both breadth fetches)
   Only search the web when the script prints "Auto-fetch 50DMA breadth: FAILED".
   Barchart and similar sites block automated fetches; do not rely on them.

3. CBOE Equity Put/Call Ratio
   AUTO-FETCHED from Cboe daily market statistics (no API key):
   https://cdn.cboe.com/data/us/options/market_statistics/daily/YYYY-MM-DD_daily_options
   The script tries the as-of date, then steps back up to 5 weekdays.
   Valid range: 0.30-1.50 (values outside are rejected)
   Override: --put-call [VALUE] --put-call-date [YYYY-MM-DD]
   Disable: --no-auto-put-call
   Only search the web when the script prints "Auto-fetch equity put/call ratio: FAILED".
   The old Cboe CSV (equitypc.csv) stopped in 2019 and YCharts refuses automated
   fetches; do not use them.

4. [OPTIONAL] VIX Term Structure
   Values: steep_contango / contango / flat / backwardation
   Primary search: "VIX VIX3M ratio term structure today"
   Fallback: "VIX futures term structure contango backwardation"
   Note: Auto-detected from FMP API if VIX3M quote available.
   CLI --vix-term overrides auto-detection.

5. [OPTIONAL] Margin Debt YoY %
   Primary search: "FINRA margin debt latest year over year percent"
   Fallback: "NYSE margin debt monthly"
   Note: Typically 1-2 months lagged. Record the reporting month.
```

### Phase 2: Execute Python Script

Run the script with collected data as CLI arguments:

```bash
python3 skills/market-top-detector/scripts/market_top_detector.py \
  --api-key $FMP_API_KEY \
  --breadth-50dma [VALUE] --breadth-50dma-date [YYYY-MM-DD] \
  --put-call [VALUE] --put-call-date [YYYY-MM-DD] \
  --vix-term [steep_contango|contango|flat|backwardation] \
  --margin-debt-yoy [VALUE] --margin-debt-date [YYYY-MM-DD] \
  --output-dir reports/ \
  --context "Consumer Confidence=[VALUE]" "Gold Price=[VALUE]"
# 200DMA and 50DMA breadth are auto-fetched from TraderMonty CSV and the
# equity put/call ratio from Cboe daily statistics. Pass --breadth-200dma,
# --breadth-50dma or --put-call (with their --*-date) only to override.
# Disable with --no-auto-breadth / --no-auto-put-call.
```

The script will:
1. Fetch S&P 500, QQQ, VIX quotes and history from FMP API
2. Fetch Leading ETF (ARKK, WCLD, IGV, XBI, SOXX, SMH, KWEB, TAN) data
3. Fetch Sector ETF (XLU, XLP, XLV, VNQ, XLK, XLC, XLY) data
4. Calculate all 6 components
5. Generate composite score and reports

### Phase 3: Present Results

Present the generated Markdown report to the user, highlighting:
- Composite score and risk zone
- Data freshness warnings (if any data older than 3 days)
- Strongest warning signal (highest component score)
- Historical comparison (closest past top pattern)
- What-if scenarios (sensitivity to key changes)
- Recommended actions based on risk zone
- Follow-Through Day status (if applicable)
- Delta vs previous run (if prior report exists)

---

---

## 6. Resources

**References:**

- `skills/market-top-detector/references/distribution_day_guide.md`
- `skills/market-top-detector/references/historical_tops.md`
- `skills/market-top-detector/references/market_top_methodology.md`

**Scripts:**

- `skills/market-top-detector/scripts/breadth_csv_client.py`
- `skills/market-top-detector/scripts/fmp_client.py`
- `skills/market-top-detector/scripts/historical_comparator.py`
- `skills/market-top-detector/scripts/market_top_detector.py`
- `skills/market-top-detector/scripts/report_generator.py`
- `skills/market-top-detector/scripts/scenario_engine.py`
- `skills/market-top-detector/scripts/scorer.py`
- `skills/market-top-detector/scripts/utils.py`
