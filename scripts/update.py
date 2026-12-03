#Weekly update: pulls the Treasury curve, recomputes the disability claim reserve, and saves charts and exports
import os
import sqlite3
from pathlib import Path

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
from matplotlib.ticker import FuncFormatter, PercentFormatter
import matplotlib.dates as mdates

import numpy as np
import pandas as pd
import requests
from dotenv import load_dotenv

#paths built from this file's location, so the script runs the same from any folder and on GitHub Actions
ROOT = Path(__file__).resolve().parent.parent
DB = ROOT / "data" / "disability.db"

load_dotenv(ROOT / ".env")
api_key = os.getenv("FRED_API_KEY")
if not api_key:
    raise RuntimeError("FRED_API_KEY not found. Check .env or the GitHub secret")






#Treasury curve
codes = ["DGS1", "DGS2", "DGS3", "DGS5", "DGS7", "DGS10", "DGS20", "DGS30"]
maturities = [1, 2, 3, 5, 7, 10, 20, 30]

url = "https://api.stlouisfed.org/fred/series/observations"
frames = []
for code in codes + ["DAAA"]:
    params = {"series_id": code, "api_key": api_key, "file_type": "json",
              "sort_order": "desc", "limit": 10}
    response = requests.get(url, params=params, timeout=30)
    response.raise_for_status()
    df = pd.DataFrame(response.json()["observations"])[["date", "value"]]
    df["series"] = code
    frames.append(df)

yields = pd.concat(frames, ignore_index=True)
yields["value"] = pd.to_numeric(yields["value"], errors="coerce")

#newest date where every series has a value
wide = yields.pivot(index="date", columns="series", values="value").dropna()
if wide.empty:
    raise RuntimeError("No date in the last 10 days has every yield")
curve = wide.iloc[-1] / 100
curve_date = curve.name
curve_yields = [curve[c] for c in codes]

curve_table = (curve * 100).reset_index()
curve_table.columns = ["series", "yield"]
curve_table["date"] = curve_date

conn = sqlite3.connect(DB)
curve_table.to_sql("yield_curve", conn, if_exists="replace", index=False)
conn.close()

print("Curve date:", curve_date)
print(curve_table.to_string(index=False))






#Reserve
conn = sqlite3.connect(DB)
recovery = pd.read_sql("SELECT * FROM recovery_rates", conn)
death = pd.read_sql("SELECT * FROM death_rates", conn)
ep_factors = pd.read_sql("SELECT * FROM ep_factors", conn)
definition = pd.read_sql("SELECT * FROM definition_factors", conn)
conn.close()

#monthly recovery and death rates for every future month of a claim, following the SOA's lookup rules (see notebook 2)
def claim_rates(age, sex, dur_now, ep=6, end_age=65):
    band = 17 + 5 * min(13, max(0, (age - 15) // 5))
    last_dur = (end_age - age) * 12
    m = pd.DataFrame({"dur": range(dur_now + 1, last_dur + 1)})
    m["dur_group"] = m["dur"].where(m["dur"] <= 84, 96 + (m["dur"] - 85) // 12 * 12)
    m["rec_group"] = m["dur_group"].clip(upper=252)
    m["ep_dur"] = (m["dur"] - ep).clip(upper=19)
    m["def_row"] = ((m["dur"] - 1) // 12).clip(upper=20)

    rec = recovery[(recovery["sex"] == sex) & (recovery["age_band"] == band)]
    dth = death[(death["sex"] == sex) & (death["age_band"] == band)]
    m = m.merge(rec[["dur", "rate"]].rename(columns={"dur": "rec_group", "rate": "base_recovery"}), on="rec_group", how="left")
    m = m.merge(dth[["dur", "rate"]].rename(columns={"dur": "dur_group", "rate": "base_death"}), on="dur_group", how="left")
    m = m.merge(ep_factors.rename(columns={"recovery": "ep_recovery", "death": "ep_death"}), on="ep_dur", how="left")
    m["def_factor"] = definition["unknown"].values[m["def_row"]]

    m["recovery_rate"] = m["base_recovery"] * m["ep_recovery"] * m["def_factor"]
    m["death_rate"] = m["base_death"] * m["ep_death"]
    m["months_ahead"] = range(1, len(m) + 1)
    m["p_open"] = (1 - m["recovery_rate"] - m["death_rate"]).cumprod()
    return m

#present value of future benefits, paid at the end of each month the claim is open (see notebook 4)
#yields: a past curve for the history backfill; None uses this week's curve
def reserve(age, sex, dur_now, benefit, shift=0.0, spread=0.0, yields=None):
    m = claim_rates(age, sex, dur_now)
    years = m["months_ahead"] / 12
    rate = np.interp(years, maturities, curve_yields if yields is None else yields) + shift + spread
    m["discount_factor"] = (1 + rate) ** -years
    m["pv"] = benefit * m["p_open"] * m["discount_factor"]
    return m["pv"].sum(), m

#example claim: man disabled at 45, 6 months into benefits, $3,000 a month
benefit = 3000
claim_reserve, detail = reserve(45, "M", 12, benefit)
if detail[["recovery_rate", "death_rate"]].isna().any().any():
    raise RuntimeError("Blank rates found. Check the table lookups")

down = reserve(45, "M", 12, benefit, shift=-0.01)[0]
up = reserve(45, "M", 12, benefit, shift=0.01)[0]
eff_duration = (down - up) / (2 * claim_reserve * 0.01)
aaa_reserve = reserve(45, "M", 12, benefit, spread=curve["DAAA"] - curve["DGS20"])[0]

print(f"Reserve: ${claim_reserve:,.0f}   down 1 pt: ${down:,.0f}   up 1 pt: ${up:,.0f}")
print(f"Effective duration: {eff_duration:.2f}   Aaa: ${aaa_reserve:,.0f}")






#History and chart data
#one row per curve date, so the history grows each week
#delete-then-insert means rerunning on the same curve replaces that row instead of duplicating it
#history values for one curve: reserve, ±1 point, effective duration, Aaa
def history_entry(date, c):
    ys = [c[code] for code in codes]
    base = reserve(45, "M", 12, benefit, yields=ys)[0]
    dn = reserve(45, "M", 12, benefit, shift=-0.01, yields=ys)[0]
    upv = reserve(45, "M", 12, benefit, shift=0.01, yields=ys)[0]
    aaa = reserve(45, "M", 12, benefit, spread=c["DAAA"] - c["DGS20"], yields=ys)[0]
    return {"date": date, "treasury_10yr": c["DGS10"] * 100, "treasury_20yr": c["DGS20"] * 100,
            "reserve": round(base), "reserve_down_1pt": round(dn), "reserve_up_1pt": round(upv),
            "eff_duration": round((dn - upv) / (2 * base * 0.01), 2), "aaa_reserve": round(aaa)}

conn = sqlite3.connect(DB)
conn.execute("""CREATE TABLE IF NOT EXISTS reserve_history (
    date TEXT, treasury_10yr REAL, treasury_20yr REAL, reserve REAL,
    reserve_down_1pt REAL, reserve_up_1pt REAL, eff_duration REAL, aaa_reserve REAL)""")

#one-time backfill: if the history is nearly empty, fill in each Friday since January 2025 from past FRED yields
#frequency "wef" = weekly, ending Friday; "eop" = take the last value of each week
if pd.read_sql("SELECT COUNT(*) AS n FROM reserve_history", conn)["n"].iloc[0] < 2:
    past_frames = []
    for code in codes + ["DAAA"]:
        params = {"series_id": code, "api_key": api_key, "file_type": "json",
                  "observation_start": "2025-01-01", "frequency": "wef", "aggregation_method": "eop"}
        response = requests.get(url, params=params, timeout=30)
        response.raise_for_status()
        df = pd.DataFrame(response.json()["observations"])[["date", "value"]]
        df["series"] = code
        past_frames.append(df)
    past = pd.concat(past_frames, ignore_index=True)
    past["value"] = pd.to_numeric(past["value"], errors="coerce")
    past = past.pivot(index="date", columns="series", values="value").dropna() / 100
    backfill = pd.DataFrame([history_entry(d, row) for d, row in past.iterrows()])
    conn.execute("DELETE FROM reserve_history")
    conn.commit()
    backfill.to_sql("reserve_history", conn, if_exists="append", index=False)
    print(f"Backfilled {len(backfill)} weeks")

#keep the history to one point per week: drop earlier non-Friday rows (from manual runs), keeping only the newest
conn.execute("DELETE FROM reserve_history WHERE strftime('%w', date) != '5' AND date < ?", (curve_date,))

#this run's curve: delete-then-insert so a rerun on the same date replaces the row instead of duplicating it
conn.execute("DELETE FROM reserve_history WHERE date = ?", (curve_date,))
conn.commit()
pd.DataFrame([history_entry(curve_date, curve)]).to_sql("reserve_history", conn, if_exists="append", index=False)

#the reserve at every month of the claim, for men disabled at 35, 45, and 55
rows = []
for age in [35, 45, 55]:
    for d in range(7, (65 - age) * 12):
        rows.append({"age": age, "dur_now": d, "years_paid": (d - 6) / 12,
                     "reserve": reserve(age, "M", d, benefit)[0]})
reserve_by_duration = pd.DataFrame(rows)

#how the example claim ends over time: still open, recovered, or died
p_start = detail["p_open"].shift(1, fill_value=1)
claim_paths = pd.DataFrame({"years_ahead": detail["months_ahead"] / 12,
                            "open": detail["p_open"],
                            "recovered": (p_start * detail["recovery_rate"]).cumsum(),
                            "died": (p_start * detail["death_rate"]).cumsum()})

#the reserve if every rate moved from 2 points down to 2 points up
shifts = np.round(np.arange(-0.02, 0.0201, 0.0025), 4)
rate_sensitivity = pd.DataFrame({"shift": shifts,
                                 "reserve": [reserve(45, "M", 12, benefit, shift=s)[0] for s in shifts]})

reserve_by_duration.to_sql("reserve_by_duration", conn, if_exists="replace", index=False)
claim_paths.to_sql("claim_paths", conn, if_exists="replace", index=False)
rate_sensitivity.to_sql("rate_sensitivity", conn, if_exists="replace", index=False)
history = pd.read_sql("SELECT * FROM reserve_history ORDER BY date", conn)
conn.close()

print(len(reserve_by_duration), len(claim_paths), len(rate_sensitivity), "chart rows")
print(f"History: {len(history)} weeks")






#Charts
IMAGES = ROOT / "images"
IMAGES.mkdir(exist_ok=True)
ts = pd.Timestamp(curve_date)
curve_label = f"{ts:%B} {ts.day}, {ts.year}"

dollars = FuncFormatter(lambda x, _: f"${x / 1000:,.0f}K" if x else "$0")

def style(ax, title, subtitle):
    ax.text(0, 1.1, title, transform=ax.transAxes, fontsize=14)
    ax.set_title(subtitle, loc="left", fontsize=10, color="grey", pad=8)
    ax.spines[["top", "right"]].set_visible(False)
    ax.grid(axis="y", alpha=0.3)

#chart 1: reserve over the life of a claim
fig, ax = plt.subplots(figsize=(10, 5.5))
colors = {35: "#7fb3d5", 45: "#1f4e79", 55: "#d95f02"}
for age, group in reserve_by_duration.groupby("age"):
    ax.plot(group["years_paid"], group["reserve"], color=colors[age], linewidth=2.5 if age == 45 else 2)
    top = group.loc[group["reserve"].idxmax()]
    ax.text(top["years_paid"] + 0.8, top["reserve"] + 6000, f"Disabled at {age}", color=colors[age], fontsize=10, fontweight="bold")

peak = reserve_by_duration[reserve_by_duration["age"] == 45].loc[lambda d: d["reserve"].idxmax()]
ax.annotate(f"Peak: ${peak['reserve']:,.0f}\nafter {peak['years_paid']:.1f} years", xy=(peak["years_paid"], peak["reserve"]),
            xytext=(0, -55), textcoords="offset points", ha="center", fontsize=9, color="#1f4e79",
            arrowprops=dict(arrowstyle="-", color="#1f4e79", lw=0.8))
ax.yaxis.set_major_formatter(dollars)
ax.set_xlabel("Years since benefits began")
style(ax, "The reserve rises before it falls", "Money the insurer must set aside for a man receiving $3,000 a month until 65, by years since benefits began")
fig.text(0.01, -0.02, f"Lines end when benefits stop at age 65. 2012 GLTD valuation table (no diagnosis, 6-month elimination period), discounted at the Treasury curve as of {curve_label}. Sources: SOA, FRED.", fontsize=8, color="grey")
fig.savefig(IMAGES / "reserve_by_duration.png", dpi=200, bbox_inches="tight")
plt.close(fig)

#chart 2: how the claim ends
fig, ax = plt.subplots(figsize=(10, 5.5))
x = claim_paths["years_ahead"]
ax.stackplot(x, claim_paths["open"], claim_paths["recovered"], claim_paths["died"], colors=["#1f4e79", "#7fb3d5", "#bbbbbb"])
last = claim_paths.iloc[-1]
labels = [("Still on claim", last["open"], last["open"] / 2, "white"),
          ("Recovered", last["recovered"], last["open"] + last["recovered"] / 2, "#1f4e79"),
          ("Died", last["died"], last["open"] + last["recovered"] + last["died"] / 2, "black")]
for name, share, y, color in labels:
    ax.text(x.max() - 0.3, y, f"{name} {share:.0%}", ha="right", va="center", fontsize=10, color=color)
ax.yaxis.set_major_formatter(PercentFormatter(1))
ax.set_xticks([0, 5, 10, 15, 19])
ax.set_xticklabels(["0", "5", "10", "15", "19\n(age 65)"])
ax.set_xlabel("Years from now", labelpad=2)
ax.set_xlim(0, x.max())
ax.set_ylim(0, 1)
style(ax, "Around a third of claims last until 65", "How a claim ends for a man disabled at 45, now 46 and 6 months into benefits")
ax.spines[["left", "bottom"]].set_visible(False)
ax.grid(False)
fig.text(0.01, -0.05, "2012 GLTD valuation table, no diagnosis, 6-month elimination period. Source: SOA.", fontsize=8, color="grey")
fig.savefig(IMAGES / "claim_paths.png", dpi=200, bbox_inches="tight")
plt.close(fig)

#chart 3: interest rate sensitivity
fig, ax = plt.subplots(figsize=(10, 5.5))
ax.plot(rate_sensitivity["shift"] * 100, rate_sensitivity["reserve"], color="#1f4e79", linewidth=2.5)
ax.scatter([0], [claim_reserve], color="#d95f02", zorder=3)
ax.annotate(f"Current rates: ${claim_reserve:,.0f}", xy=(0, claim_reserve), xytext=(10, 10), textcoords="offset points", fontsize=9, color="#d95f02")
for s, value in [(-0.01, down), (0.01, up)]:
    ax.scatter([s * 100], [value], color="#1f4e79", zorder=3)
    ax.annotate(f"{s * 100:+.0f} point: ${value:,.0f}", xy=(s * 100, value), xytext=(10, 10), textcoords="offset points", fontsize=9, color="#1f4e79")
ax.yaxis.set_major_formatter(dollars)
ax.xaxis.set_major_formatter(FuncFormatter(lambda x, _: f"{x:+.1f}" if x else "0"))
ax.set_xlabel("Change in every interest rate (percentage points)", labelpad=10)
style(ax, "Lower rates raise the reserve", "Reserve for the same claim if the whole Treasury curve moved up or down")
fig.text(0.01, -0.02, f"Effective duration {eff_duration:.1f} years. Treasury curve as of {curve_label}. Sources: SOA, FRED.", fontsize=8, color="grey")
fig.savefig(IMAGES / "rate_sensitivity.png", dpi=200, bbox_inches="tight")
plt.close(fig)

#chart 4: the same claim's reserve each week, with the 20-year Treasury yield below
history = history.assign(date=pd.to_datetime(history["date"]))
latest = history.iloc[-1]
low = history.loc[history["reserve"].idxmin()]

fig, (ax1, ax2) = plt.subplots(2, 1, figsize=(10, 6.5), sharex=True, gridspec_kw={"height_ratios": [2, 1]})
fig.subplots_adjust(hspace=0.25)

#top panel: reserve
ax1.plot(history["date"], history["reserve"], color="#1f4e79", linewidth=2.5)
ax1.scatter([latest["date"]], [latest["reserve"]], color="#d95f02", zorder=3)
ax1.annotate(f"${latest['reserve']:,.0f}", xy=(latest["date"], latest["reserve"]), xytext=(8, 0),
             textcoords="offset points", va="center", fontsize=9, color="#d95f02")
ax1.annotate(f"Low: ${low['reserve']:,.0f}", xy=(low["date"], low["reserve"]), xytext=(-12, -4),
             textcoords="offset points", ha="right", va="center", fontsize=9, color="#1f4e79")
ax1.set_ylim(bottom=low["reserve"] - 5000)
ax1.yaxis.set_major_formatter(dollars)
style(ax1, "The reserve moves opposite to interest rates",
      "Reserve for the same claim (man disabled at 45, 6 months into benefits, $3,000 a month), valued each week")

#bottom panel: 20-year Treasury yield, titled like a subtitle instead of a rotated axis label
ax2.plot(history["date"], history["treasury_20yr"], color="#7fb3d5", linewidth=2)
ax2.scatter([latest["date"]], [latest["treasury_20yr"]], color="#d95f02", zorder=3)
ax2.annotate(f"{latest['treasury_20yr']:.2f}%", xy=(latest["date"], latest["treasury_20yr"]), xytext=(8, 0),
             textcoords="offset points", va="center", fontsize=9, color="#d95f02")
ax2.annotate(f"High: {low['treasury_20yr']:.2f}%", xy=(low["date"], low["treasury_20yr"]), xytext=(-12, 4),
             textcoords="offset points", ha="right", va="center", fontsize=9, color="#7fb3d5")
ax2.set_title("20-year Treasury yield", loc="left", fontsize=10, color="grey", pad=6)
ax2.yaxis.set_major_formatter(FuncFormatter(lambda y, _: f"{y:.1f}%"))
ax2.spines[["top", "right"]].set_visible(False)
ax2.grid(axis="y", alpha=0.3)

#dotted line linking the reserve's low to that week's yield
for ax in (ax1, ax2):
    ax.axvline(low["date"], color="grey", linestyle=":", linewidth=0.8, zorder=0)

#quarterly date ticks, and end the axis just past the latest week (room for the labels, no empty months)
ax2.xaxis.set_major_locator(mdates.MonthLocator(bymonth=[1, 4, 7, 10]))
ax2.xaxis.set_major_formatter(mdates.DateFormatter("%b %Y"))
ax2.set_xlim(history["date"].min() - pd.Timedelta(days=10), latest["date"] + pd.Timedelta(days=40))

fig.text(0.01, 0.03, f"Claim held at the same point each week, so only rates change. Updated weekly, latest curve {curve_label}. Sources: SOA, FRED.",
         fontsize=8, color="grey")
fig.savefig(IMAGES / "reserve_history.png", dpi=200, bbox_inches="tight")
plt.close(fig)

print("Charts saved")





#Exports for Excel
EXPORTS = ROOT / "exports"
EXPORTS.mkdir(exist_ok=True)

#reserve per $1,000 of monthly benefit for every age at disability, sex, and months of benefits paid (every 6 months)
#the reserve scales directly with the benefit, so Excel multiplies by benefit / 1,000 instead of rerunning the model
grid = []
for age in range(25, 61):
    for sex in ["M", "F"]:
        for months_paid in range(0, (65 - age) * 12 - 6, 6):
            grid.append({"age": age, "sex": sex, "months_paid": months_paid,
                         "reserve_per_1000": round(reserve(age, sex, 6 + months_paid, 1000)[0], 2)})
reserve_grid = pd.DataFrame(grid)

reserve_grid.to_csv(EXPORTS / "reserve_grid.csv", index=False)
history.assign(date=history["date"].dt.strftime("%Y-%m-%d")).to_csv(EXPORTS / "reserve_history.csv", index=False)
rate_sensitivity.to_csv(EXPORTS / "rate_sensitivity.csv", index=False)
curve_table.to_csv(EXPORTS / "yield_curve.csv", index=False)

print(f"Exports saved: {len(reserve_grid)} grid rows")

