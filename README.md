<a href="https://shaneghim.github.io/" style="display:inline-block;padding:4px 12px;border:1px solid #d6dbe1;border-radius:999px;font-family:Helvetica,Arial,sans-serif;font-size:0.85rem;color:#1f4e79;text-decoration:none;background:#fff;">← All projects</a>

# Long-Term Disability Claim Reserves: How Much Should an Insurer Hold for an Open Claim?

[![Weekly update](https://github.com/shaneghim/disabilityreserves/actions/workflows/weekly_update.yml/badge.svg)](https://github.com/shaneghim/disabilityreserves/actions/workflows/weekly_update.yml)

This project tracks how much an insurer needs to hold today for an open group long-term disability claim, and how that amount moves with interest rates. A Python pipeline builds the reserve from the SOA's 2012 group LTD valuation table and the current Treasury yield curve, stores the results in a SQLite database, and updates the charts and an Excel calculator on its own every week through GitHub Actions.

The example claim is a man disabled at 45, 6 months into benefits, receiving \$3,000 a month until he recovers, dies, or reaches 65. The numbers in our data below are as of the December 1, 2026 Treasury curve.

[Download the Excel calculator](https://github.com/shaneghim/disabilityreserves/raw/main/disabilityreserves.xlsx)

![Reserve over time](images/reserve_history.png)

**Data**

- **Termination rates:** monthly recovery and death rates by sex, age when disabled, and time on claim, plus elimination period and definition of disability factors, from the SOA's [2012 Group Long-Term Disability Valuation Table](https://www.soa.org/resources/experience-studies/2013/group-ltd-2012-table/).
- **Interest rates:** Treasury yields at 1, 2, 3, 5, 7, 10, 20, and 30 years, and Moody's Aaa corporate yield, from [FRED](https://fred.stlouisfed.org/series/DGS20).

I use the no-diagnosis rates, which average across all conditions, a 6-month elimination period, and the "Unknown" definition of disability column.

<ins>Terminology</ins>

Claim reserve: the money an insurer holds today to pay all future benefits on a claim that's already open.

Elimination period: the waiting period before benefits start, here 6 months.

Continuance: the chance a claim is still open at a given future month.

Valuation table: a table with a built-in margin (recoveries cut 15% and deaths 27.25%), so reserves come out conservative on purpose.

Effective duration: about how much the reserve changes, in percent, for a 1-point change in every interest rate.

**Method**

<ins>Termination rates</ins>

For each future month until 65, I look up the claim's recovery and death rates following the SOA's own lookup rules: the variable specifications on the workbook's documentation tab, the formulas on its sample sheet, and its VBA functions. I used AI to help work through the formulas and code. The chance the claim survives each month is 1 − recovery rate − death rate, and multiplying those month by month gives the chance it's still open at every future month.

<ins>Discount rates</ins>

I filled in a rate for each future month with straight lines between the Treasury maturities and discounted with v\^t = (1 + i)\^(−t). Treasuries are the base case, and the Aaa corporate yield shows how much the result depends on that choice.

<ins>Reserve</ins>

Reserve = the total sum of benefit × chance the claim is still open × discount factor, divided by every future month to 65, with benefits paid at the end of each month. To measure interest rate risk, I shifted the whole curve 1 point down and up to get effective duration and convexity (Exam FM). I also built the full probability distribution of how many months get paid, with its expected value, variance, and percentiles (Exam P).

**Results**

| Measure                               |      Value |
|---------------------------------------|-----------:|
| Claim reserve                         |  \$257,365 |
| If every rate falls 1 point           |  \$274,879 |
| If every rate rises 1 point           |  \$241,689 |
| Effective duration                    | 6.45 years |
| Discounted at Aaa corporate yields    |  \$246,674 |
| Chance the claim lasts until 65       |        37% |
| Ends by recovery / by death           |  31% / 32% |
| Expected months of benefits remaining |        125 |

![Reserve by time on claim](images/reserve_by_duration.png)

![How a claim ends](images/claim_paths.png)

![Interest rate sensitivity](images/rate_sensitivity.png)

**Findings**

The reserve moves opposite to interest rates. As the 20-year Treasury yield rose from 4.57% in February 2026 to 5.67% in October, the reserve for the same claim fell from \$277,122 to \$254,266, a drop of about \$23,000. This shows why insurers typically back long liabilities like these with long bonds: if rates fall, the reserve and the bonds rise in value together.

We also see the reserve rises before it falls. Even though fewer months are left, it grows for the first few years of a claim and peaks after around 3.5 years of benefits. Many claims recover early, but once a claim has lasted a few years, it's much more likely to keep going. Looking at age, the reserve peaks for people disabled around their 40s. Younger claimants have more years until 65 but recover more often, while older claimants rarely recover but have little time left.

Around a third of claims last until 65, and the rest end about equally by recovery and death. The chance of recovery or death cuts the value by around 42% compared with collecting every month until 65, and discounting cuts the expected benefits by around 30%. No single claim lands on the reserve: about a quarter end within two years while more than a third run to 65, so the standard deviation is over \$177,000. Across many claims, the short ones and the long ones balance out (the law of large numbers), which is why an insurer can hold the

**Automation and Excel**

Every Tuesday morning, GitHub Actions runs `scripts/update.py`, which pulls the latest Treasury curve, recalculates the reserve, adds a row to the weekly history, redraws the charts, and saves the results back to this repo. Tuesday is chosen so the latest curve is always a Friday's, which keeps the history evenly spaced. The Excel workbook (`disabilityreserves.xlsx`) reads the CSVs in `exports/` through Power Query and refreshes when it opens. Its calculator takes age when disabled, sex, months of benefits paid, and monthly benefit, and returns the reserve at this week's rates with a multi-condition XLOOKUP. You can see every run in the [workflow history](https://github.com/shaneghim/disabilityreserves/actions/workflows/weekly_update.yml), and each update is saved as a "Weekly update" commit.

**Files**

- `notebooks/1_gltd_tables.ipynb`: loads the SOA table and saves it to SQLite
- `notebooks/2_termination_rates.ipynb`: monthly recovery and death rates and continuance
- `notebooks/3_discount_rates.ipynb`: Treasury curve and discount factors
- `notebooks/4_reserve.ipynb`: the reserve, interest rate sensitivity, and distribution of months paid
- `notebooks/5_charts.ipynb`: reserve by time on claim, claim outcomes, and sensitivity charts
- `scripts/update.py`: the full weekly pipeline, including the reserve history
- `.github/workflows/weekly_update.yml`: the weekly schedule
- `data/disability.db`: SQLite database with every table
- `exports/`: CSVs for Excel
- `images/`: charts used on this page
- `disabilityreserves.xlsx`: Excel calculator

<ins>To rerun it</ins>

1.  Download the SOA workbook from the link above into `data/` (only needed for notebook 1).
2.  Get a free API key from [FRED](https://fredaccount.stlouisfed.org) and save it in a `.env` file as `FRED_API_KEY`.
3.  Create a Python environment and install the packages: `pip install -r requirements.txt`, plus `jupyter` and `openpyxl` for the notebooks.
4.  Run `python scripts/update.py`, or run the notebooks in order.

**What's next**

I could add the diagnosis-specific rates to show how much the reserve depends on the condition, and value a small block of claims instead of one to show the law of large numbers directly.

**Limitations**

This project values a single claim with the no-diagnosis rates, while real reserves are set on blocks of claims and vary by diagnosis. It pays benefits at the end of each month, ignores offsets like Social Security, and treats Treasury par yields as spot rates with straight-line interpolation. Recovery rates past 21 years on claim reuse the table's last row, the valuation margin makes the reserve conservative rather than a best estimate, and the Excel calculator rounds months paid down to the nearest 6.
