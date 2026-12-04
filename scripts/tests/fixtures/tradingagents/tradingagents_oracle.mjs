// Portions Copyright 2026 Tauric Research, Apache-2.0; reference outputs from TradingAgents' compiled compute code.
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
