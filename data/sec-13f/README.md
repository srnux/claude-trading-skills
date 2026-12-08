# SEC Form 13F data sets (manual download)

Big-investor holdings filed with the SEC on Form 13F. Used as the
"institutional flows" input of `/regime` (exposure-coach).

## Where to download

https://www.sec.gov/data-research/sec-markets-data/form-13f-data-sets

Each ZIP covers the filings made in a 3-month window. Since March 2024 the
windows end in February, May, August and November, and the SEC posts each file
shortly after the window closes. Each file is about 80-100 MB.

## Where to place it

Save the ZIP here unchanged, under its original name, for example:

    data/sec-13f/01jun2026-31aug2026_form13f.zip

Do not unzip it. The ZIPs are git-ignored and never committed.

## Which files to keep

Keep the two newest. Comparing two windows shows what big investors bought
and sold between the two quarters (13F holdings are filed up to 45 days after
the quarter ends):

| ZIP window | Holds mostly the quarter ending |
|---|---|
| 01mar-31may | 31 March |
| 01jun-31aug | 30 June |
| 01sep-30nov | 30 September |
| 01dec-28/29feb | 31 December |

## When a new file is due

`/regime` checks this folder. When the newest ZIP here is older than the
window the SEC should have published by now, it asks you to download the
new one.
