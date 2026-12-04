# Trade Republic to tradable symbol map

`scripts/portfolio_reader.py` reads the two tables below to turn the holdings table of a
portfolio file into symbols the data layer can fetch. Edit the tables, not the code.

## Type rules

Each row of the portfolio's `Type` column maps to a symbol suffix and a venue. US symbols
route through Tauric, Alpaca and FMP; every other venue routes through `eu_bars`, which is
yfinance (optional: without it those holdings are left out of the correlation with a note).

| Type | Suffix | Venue |
|------|--------|-------|
| Stock (US) | | US |
| Stock (DE) | .DE | XETRA |
| Stock (DK) | .CO | CPH |
| ETF | .DE | XETRA |

ETFs are assumed to be EU-domiciled UCITS funds traded on Xetra. A type that is not listed
here keeps the row with `ticker: null` and a note; it is never dropped silently.

## Pair rule

A ticker written as a pair, `ABC / XYZ`, is a German listing code next to the US ticker.
The reader picks the US ticker:

1. A side that contains a digit is the German code (for example `AB1`), so the other side wins.
2. Otherwise the longer side wins.
3. If both sides have the same length, the first one is used and the row gets a note asking
   for an override below.

## Overrides

Exact Instrument names (as Trade Republic shows them) that need a specific symbol. An
override wins over the type rule and the pair rule. Add a row when a pair is picked wrongly
or a name needs a listing other than its type's default.

| Instrument | Symbol | Why |
|------------|--------|-----|
