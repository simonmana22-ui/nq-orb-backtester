"""Mean-reversion study: buy an index fund after a short, sharp dip; sell on the bounce.

Daily data, 2016-2026. Variants are chosen on 2016-2020 (QQQ + SPY) and then checked on
2021-2026, plus on IWM and DIA, which play no part in the choice.
    python research_mr.py /home/user/data
"""
import itertools, sys
import numpy as np
import pandas as pd

COST = 0.0001          # 1 basis point a side (spread + fees), on top of using closing prices
SPLIT = "2021-01-01"   # in-sample before, out-of-sample from


def load(folder, sym):
    d = pd.read_csv(f"{folder}/{sym.lower()}_1d.csv", parse_dates=["date"])
    c = d["close"]
    delta = c.diff()
    up, dn = delta.clip(lower=0), -delta.clip(upper=0)
    a = 1 / 2                                           # Wilder RSI(2)
    rs = up.ewm(alpha=a, adjust=False).mean() / dn.ewm(alpha=a, adjust=False).mean()
    d["rsi2"] = 100 - 100 / (1 + rs)
    d["sma5"] = c.rolling(5).mean()
    d["sma200"] = c.rolling(200).mean()
    return d.dropna().reset_index(drop=True)


def trades(d, p):
    """List of (entry_date, pct_return, days_held)."""
    out, i, n = [], 0, len(d)
    o, c = d["open"].values, d["close"].values
    while i < n - 1:
        row = d.iloc[i]
        ok = row["rsi2"] < p["rsi"] and (not p["trend"] or row["close"] > row["sma200"])
        if not ok:
            i += 1
            continue
        e = i if p["entry"] == "close" else i + 1
        entry = c[i] if p["entry"] == "close" else o[i + 1]
        j = e
        while j < n - 1:
            j += 1
            r = d.iloc[j]
            if (p["exit"] == "sma5" and r["close"] > r["sma5"]) or \
               (p["exit"] == "rsi70" and r["rsi2"] > 70) or (j - e) >= p["max_hold"]:
                break
        ret = c[j] / entry - 1 - 2 * COST
        out.append((d["date"].iloc[i], ret, j - e))
        i = j + 1
    return out


def stats(tr, days_total):
    if not tr:
        return dict(n=0)
    r = np.array([t[1] for t in tr])
    eq = np.cumprod(1 + r)
    dd = (1 - eq / np.maximum.accumulate(eq)).max()
    years = days_total / 252
    return dict(n=len(r), per_year=len(r) / years, win=(r > 0).mean(), avg=r.mean(),
                avg_win=r[r > 0].mean() if (r > 0).any() else 0, avg_loss=r[r <= 0].mean() if (r <= 0).any() else 0,
                worst=r.min(), total=eq[-1] - 1, cagr=eq[-1] ** (1 / years) - 1, maxdd=dd,
                in_mkt=sum(t[2] + 1 for t in tr) / days_total)


GRID = dict(rsi=[5, 10, 15, 25], trend=[True, False], entry=["close", "open"],
            exit=["sma5", "rsi70"], max_hold=[5, 10])


def fmt(s):
    if not s.get("n"):
        return "no trades"
    return (f"{s['n']:3d} tr ({s['per_year']:4.1f}/yr) win {100*s['win']:3.0f}% avg {100*s['avg']:+.2f}% "
            f"(win {100*s['avg_win']:+.2f} / loss {100*s['avg_loss']:+.2f}, worst {100*s['worst']:+.1f}) "
            f"CAGR {100*s['cagr']:+5.1f}% maxDD {100*s['maxdd']:4.1f}% in mkt {100*s['in_mkt']:3.0f}%")


if __name__ == "__main__":
    folder = sys.argv[1] if len(sys.argv) > 1 else "."
    data = {s: load(folder, s) for s in ["QQQ", "SPY", "IWM", "DIA"]}
    split = pd.Timestamp(SPLIT)
    rows = []
    for vals in itertools.product(*GRID.values()):
        p = dict(zip(GRID, vals))
        res = {}
        for s in ["QQQ", "SPY"]:
            d = data[s]
            tr = trades(d, p)
            ins = d[d.date < split]
            res[s] = stats([t for t in tr if t[0] < split], len(ins))
        if min(res[s].get("n", 0) for s in res) < 20:
            continue
        rows.append((np.mean([res[s]["avg"] for s in res]), np.mean([res[s]["win"] for s in res]), p))
    rows.sort(key=lambda x: -x[0])
    print("Top 8 by average return per trade, IN-SAMPLE 2016-2020 (QQQ+SPY):")
    for avg, win, p in rows[:8]:
        print(f"  avg {100*avg:+.2f}% win {100*win:.0f}%  {p}")
    best = rows[0][2]
    print("\nChosen:", best)
    for s, d in data.items():
        tr = trades(d, best)
        for lab, sel in [("2016-20", d.date < split), ("2021-26", d.date >= split)]:
            sub = [t for t in tr if (t[0] < split) == (lab == "2016-20")]
            print(f"  {s} {lab}: {fmt(stats(sub, sel.sum()))}")
        bh = d["close"].iloc[-1] / d.loc[d.date >= split, "close"].iloc[0]
        print(f"  {s} buy-and-hold 2021-26: {100*(bh-1):+.0f}% total")
