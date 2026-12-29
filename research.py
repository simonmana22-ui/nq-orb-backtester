"""Search opening range breakout variants on years of QQQ 5-minute data, honestly.

Settings are chosen on the first period (in-sample) and then judged ONLY on a later
period they never saw (out-of-sample). Results are in R: 1R = the amount risked on a trade,
so they don't depend on account size. Costs: 2 cents a share each way, also in R.

  python research.py /path/to/qqq_5m.csv
"""
from __future__ import annotations

import itertools
import sys

import numpy as np
import pandas as pd

SPLIT = "2023-01-01"           # in-sample before, out-of-sample from here on
COST_PER_SHARE = 0.04          # round trip: slippage + fees, dollars per share


def load(path: str) -> pd.DataFrame:
    df = pd.read_csv(path)
    df["time"] = pd.to_datetime(df["time"], utc=True).dt.tz_convert("America/New_York")
    df["date"] = df["time"].dt.date
    df["mins"] = df["time"].dt.hour * 60 + df["time"].dt.minute - 570   # minutes after 9:30
    return df


def prepare_days(df: pd.DataFrame) -> list[dict]:
    days = []
    for d, g in df.groupby("date"):
        if len(g) < 70:          # half days / missing data
            continue
        days.append(dict(date=pd.Timestamp(d), m=g["mins"].to_numpy(), o=g["open"].to_numpy(),
                         h=g["high"].to_numpy(), l=g["low"].to_numpy(), c=g["close"].to_numpy()))
    # context from earlier days only (no peeking): previous close, 14-day average daily range, 20-day trend
    closes = np.array([x["c"][-1] for x in days])
    ranges = np.array([x["h"].max() - x["l"].min() for x in days])
    for i, x in enumerate(days):
        x["prev_close"] = closes[i - 1] if i else np.nan
        x["adr"] = ranges[max(0, i - 14):i].mean() if i >= 14 else np.nan
        x["sma20"] = closes[max(0, i - 20):i].mean() if i >= 20 else np.nan
    return days


def trade_day(x: dict, p: dict) -> float | None:
    """Simulate one day. Returns the result in R (after costs), or None for no trade."""
    if np.isnan(x["adr"]) or np.isnan(x["sma20"]):
        return None
    m, o, h, l, c = x["m"], x["o"], x["h"], x["l"], x["c"]
    in_rng = m < p["range"]
    if in_rng.sum() < p["range"] // 5:
        return None
    hi, lo = h[in_rng].max(), l[in_rng].min()
    width = hi - lo
    if p["max_width"] and width > p["max_width"] * x["adr"]:
        return None                                       # skip wide (already volatile) opens
    after = np.where((m >= p["range"]) & (m < p["entry_end"]))[0]
    sig = next((i for i in after if c[i] > hi or c[i] < lo), None)
    if sig is None or sig + 1 >= len(o):
        return None
    side = 1 if c[sig] > hi else -1
    if p["filter"] == "trend" and side != (1 if x["prev_close"] > x["sma20"] else -1):
        return None
    if p["filter"] == "gap" and side != (1 if o[0] > x["prev_close"] else -1):
        return None
    e = sig + 1
    entry = o[e]
    if p["stop"] == "mid":
        stop = (hi + lo) / 2
    elif p["stop"] == "far":
        stop = lo if side == 1 else hi
    else:                                                 # fixed fraction of the average daily range
        stop = entry - side * p["stop"] * x["adr"]
    risk = (entry - stop) * side
    if risk <= 0.02:
        return None
    target = entry + side * p["rr"] * risk if p["rr"] else None
    exit_px = None
    for i in range(e, len(o)):
        if m[i] >= 375:                                   # 15:45 -> exit at the open of this candle
            exit_px = o[i]
            break
        if (l[i] <= stop) if side == 1 else (h[i] >= stop):
            exit_px = stop if (o[i] - stop) * side > 0 else o[i]      # gap through the stop fills worse
            break
        if target is not None and ((h[i] >= target) if side == 1 else (l[i] <= target)):
            exit_px = target
            break
    if exit_px is None:
        exit_px = c[-1]
    return ((exit_px - entry) * side - COST_PER_SHARE) / risk


def evaluate(days: list[dict], p: dict) -> dict:
    r = np.array([v for v in (trade_day(x, p) for x in days) if v is not None])
    if len(r) < 30:
        return dict(n=len(r), avg_r=np.nan, win=np.nan, total_r=np.nan, max_dd_r=np.nan)
    eq = np.cumsum(r)
    return dict(n=len(r), avg_r=r.mean(), win=(r > 0).mean() * 100, total_r=r.sum(),
                max_dd_r=(np.maximum.accumulate(np.maximum(eq, 0)) - eq).max(),
                t_stat=r.mean() / (r.std(ddof=1) / np.sqrt(len(r))))


GRID = dict(
    range=[5, 15, 30],
    stop=["mid", "far", 0.10],
    rr=[1.0, 2.0, None],          # None = no target: hold until stopped or 15:45
    entry_end=[120, 240],         # minutes after 9:30: until 11:30 or 13:30
    filter=["none", "trend", "gap"],
    max_width=[0, 0.25],          # 0 = no filter; 0.25 = skip if the range is > 25% of the usual daily range
)


def main(path: str):
    days = prepare_days(load(path))
    ins = [x for x in days if x["date"] < pd.Timestamp(SPLIT)]
    oos = [x for x in days if x["date"] >= pd.Timestamp(SPLIT)]
    print(f"{len(days)} days: in-sample {ins[0]['date']:%Y-%m-%d}..{ins[-1]['date']:%Y-%m-%d} ({len(ins)}), "
          f"out-of-sample {oos[0]['date']:%Y-%m-%d}..{oos[-1]['date']:%Y-%m-%d} ({len(oos)})\n")
    keys = list(GRID)
    rows = []
    for combo in itertools.product(*GRID.values()):
        p = dict(zip(keys, combo))
        rows.append({**p, **{f"in_{k}": v for k, v in evaluate(ins, p).items()}})
    res = pd.DataFrame(rows).dropna(subset=["in_avg_r"])
    print(f"{len(res)} variants tested in-sample. {(res.in_avg_r > 0).mean()*100:.0f}% made money there.\n")
    # pick on in-sample only: enough trades, then best t-stat (edge relative to its noise)
    top = res[res.in_n >= 150].sort_values("in_t_stat", ascending=False).head(10).copy()
    for col in ["n", "avg_r", "win", "total_r", "max_dd_r", "t_stat"]:
        top[f"out_{col}"] = np.nan
    for i, row in top.iterrows():
        p = {k: row[k] for k in keys}
        for k, v in evaluate(oos, p).items():
            top.loc[i, f"out_{k}"] = v
    pd.set_option("display.width", 220)
    cols = keys + ["in_n", "in_avg_r", "in_win", "in_t_stat", "out_n", "out_avg_r", "out_win",
                   "out_total_r", "out_max_dd_r", "out_t_stat"]
    print("TOP 10 PICKED ON 2019-2022, THEN TESTED ON 2023-2026:")
    print(top[cols].round(3).to_string(index=False))
    base = dict(range=30, stop="mid", rr=1.5, entry_end=150, filter="none", max_width=0)
    print("\nCURRENT BOT SETTINGS for comparison:")
    print("  in-sample: ", {k: round(v, 3) for k, v in evaluate(ins, base).items()})
    print("  out-sample:", {k: round(v, 3) for k, v in evaluate(oos, base).items()})
    res.to_csv("research_results.csv", index=False)


if __name__ == "__main__":
    main(sys.argv[1] if len(sys.argv) > 1 else "qqq_5m.csv")
