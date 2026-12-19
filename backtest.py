"""Opening range breakout backtester for Nasdaq futures (NQ / MNQ).

Rules (one trade per day):
  1. Opening range = high/low of the first `range_minutes` after 9:30 New York time.
  2. Signal = first 5-minute candle that CLOSES above the range (long) or below it (short),
     inside the entry window.
  3. Entry = OPEN of the next candle (you can't buy at a close that has already happened).
  4. Stop = middle of the range, or the other side of the range.
     Target = entry +/- rr x (actual distance from entry to stop).
  5. If a candle touches both stop and target, count it as a LOSS (we can't know which came first).
  6. Anything still open at 15:55 is closed at that candle's open.
  7. Size: as many micro contracts as fit under max_risk dollars; skip the day if not even one fits.
"""
from __future__ import annotations

import argparse
from dataclasses import dataclass, replace
from pathlib import Path

import numpy as np
import pandas as pd

TZ = "America/New_York"
DATA_FILE = Path(__file__).with_name("nq_5m.csv")


@dataclass
class Settings:
    range_minutes: int = 15
    entry_start: str = "09:45"   # overwritten to range end if earlier
    entry_end: str = "12:00"
    flat_time: str = "15:55"
    stop_mode: str = "mid"       # "mid" or "other_side"
    rr: float = 1.0
    point_value: float = 2.0     # MNQ = $2/point, NQ = $20/point
    max_risk: float = 300.0      # dollars per trade
    max_contracts: int = 5
    cost_per_contract: float = 1.5   # round-trip commission + fees, dollars
    slippage_points: float = 0.5     # per side, points


# ── Data ────────────────────────────────────────────────────────────────────

def load_data(refresh: bool = False) -> pd.DataFrame:
    """5-minute NQ candles in New York time. Downloads new data and merges it with
    what was saved before, so history keeps growing past Yahoo's 60-day limit."""
    old = None
    if DATA_FILE.exists():
        old = pd.read_csv(DATA_FILE, index_col=0)
        old.index = pd.to_datetime(old.index, utc=True).tz_convert(TZ)
    if refresh or old is None:
        import yfinance as yf
        new = yf.Ticker("NQ=F").history(period="60d", interval="5m")
        new.index = new.index.tz_convert(TZ)
        new = new[["Open", "High", "Low", "Close", "Volume"]]
        df = new if old is None else pd.concat([old, new])
        df = df[~df.index.duplicated(keep="last")].sort_index()
        df.to_csv(DATA_FILE)
        return df
    return old


def load_tradingview(path: str) -> pd.DataFrame:
    """Read a CSV exported from TradingView ("Export chart data").
    Works with either time format (Unix seconds or ISO dates). Volume is optional."""
    raw = pd.read_csv(path)
    raw.columns = [c.strip().lower() for c in raw.columns]
    if "time" not in raw.columns:
        raise SystemExit(f"{path}: no 'time' column. Is this a TradingView chart export?")
    t = raw["time"]
    if pd.api.types.is_numeric_dtype(t):
        idx = pd.to_datetime(t, unit="s", utc=True)
    else:
        idx = pd.to_datetime(t, utc=True)
    df = pd.DataFrame({
        "Open": raw["open"].values, "High": raw["high"].values,
        "Low": raw["low"].values, "Close": raw["close"].values,
        "Volume": raw["volume"].values if "volume" in raw.columns else 0,
    }, index=idx.dt.tz_convert(TZ))
    df = df[~df.index.duplicated(keep="last")].sort_index()
    step = df.index.to_series().diff().mode().iloc[0]
    if step != pd.Timedelta(minutes=5):
        raise SystemExit(f"{path}: candles are {step} apart. Export from a 5-minute chart.")
    return df


# ── Backtest ────────────────────────────────────────────────────────────────

def _t(s: str):
    return pd.Timestamp(s).time()


def run(df: pd.DataFrame, s: Settings) -> pd.DataFrame:
    """Return one row per trade (or skipped signal)."""
    range_end = (pd.Timestamp("09:30") + pd.Timedelta(minutes=s.range_minutes)).time()
    entry_start = max(_t(s.entry_start), range_end)
    entry_end, flat = _t(s.entry_end), _t(s.flat_time)
    trades = []

    for day, d in df.groupby(df.index.date):
        tod = d.index.time
        rng = d[(tod >= _t("09:30")) & (tod < range_end)]
        if len(rng) < s.range_minutes // 5:
            continue  # incomplete range (holiday / missing data)
        hi, lo = rng["High"].max(), rng["Low"].min()
        mid = (hi + lo) / 2
        after = d[tod >= range_end]

        sig_i = None
        for i in range(len(after) - 1):
            t = after.index[i].time()
            if t > entry_end:
                break
            if t < entry_start:
                continue
            c = after["Close"].iloc[i]
            if c > hi or c < lo:
                sig_i = i
                break
        if sig_i is None:
            continue

        side = 1 if after["Close"].iloc[sig_i] > hi else -1
        bar = after.iloc[sig_i + 1]
        entry_time = after.index[sig_i + 1]
        entry = bar["Open"] + side * s.slippage_points
        stop = mid if s.stop_mode == "mid" else (lo if side == 1 else hi)
        risk_pts = (entry - stop) * side
        row = dict(date=day, signal_time=after.index[sig_i], entry_time=entry_time,
                   side="long" if side == 1 else "short", entry=entry, stop=stop,
                   range_pts=hi - lo, risk_pts=risk_pts)
        if risk_pts <= 0:  # price gapped through the stop before we got in
            trades.append({**row, "result": "skipped", "contracts": 0, "pnl": 0.0, "r": 0.0})
            continue
        qty = int(min(s.max_contracts, s.max_risk // (risk_pts * s.point_value)))
        if qty < 1:
            trades.append({**row, "result": "skipped", "contracts": 0, "pnl": 0.0, "r": 0.0})
            continue
        target = entry + side * s.rr * risk_pts

        exit_px, result, exit_time = None, None, None
        for ts, b in after.iloc[sig_i + 1:].iterrows():
            if ts.time() >= flat:
                exit_px, result, exit_time = b["Open"], "time_exit", ts
                break
            hit_stop = (b["Low"] <= stop) if side == 1 else (b["High"] >= stop)
            hit_tgt = (b["High"] >= target) if side == 1 else (b["Low"] <= target)
            if hit_stop:  # stop checked first: conservative when both touch
                exit_px, result, exit_time = stop, "loss", ts
                break
            if hit_tgt:
                exit_px, result, exit_time = target, "win", ts
                break
        if exit_px is None:  # data ended
            exit_px, result, exit_time = after["Close"].iloc[-1], "time_exit", after.index[-1]

        exit_px -= side * s.slippage_points if result != "win" else 0  # limit orders: no slippage
        pts = (exit_px - entry) * side
        pnl = pts * s.point_value * qty - s.cost_per_contract * qty
        trades.append({**row, "target": target, "contracts": qty, "exit_time": exit_time,
                       "exit": exit_px, "result": result, "pnl": pnl, "r": pts / risk_pts})
    return pd.DataFrame(trades)


# ── Reports ─────────────────────────────────────────────────────────────────

def summary(tr: pd.DataFrame) -> dict:
    taken = tr[tr["result"] != "skipped"] if len(tr) else tr
    n = len(taken)
    if n == 0:
        return dict(trades=0, skipped=len(tr), win_rate=np.nan, avg_r=np.nan,
                    total_pnl=0.0, max_dd=0.0)
    eq = taken["pnl"].cumsum()
    return dict(
        trades=n,
        skipped=int((tr["result"] == "skipped").sum()),
        win_rate=round(100 * (taken["pnl"] > 0).mean(), 1),
        avg_r=round(taken["r"].mean(), 3),
        total_pnl=round(taken["pnl"].sum(), 0),
        max_dd=round((eq.cummax().clip(lower=0) - eq).max(), 0),
    )


def by_time(tr: pd.DataFrame) -> pd.DataFrame:
    taken = tr[tr["result"] != "skipped"].copy()
    bins = ["09:45", "10:00", "10:30", "11:00", "12:01"]
    labels = ["9:45-10:00", "10:00-10:30", "10:30-11:00", "11:00-12:00"]
    mins = taken["signal_time"].apply(lambda t: t.hour * 60 + t.minute)
    edges = [int(b[:2]) * 60 + int(b[3:]) for b in bins]
    taken["window"] = pd.cut(mins, edges, labels=labels, right=False)
    taken["weekday"] = taken["signal_time"].apply(lambda t: t.strftime("%a"))
    g = lambda k: taken.groupby(k, observed=True).agg(
        trades=("pnl", "size"), win_rate=("pnl", lambda p: round(100 * (p > 0).mean(), 1)),
        avg_r=("r", lambda r: round(r.mean(), 2)), pnl=("pnl", "sum"))
    return g("window"), g("weekday")


def prop_sim(tr: pd.DataFrame, drawdown=2000.0, target=3000.0, daily_limit=1000.0) -> dict:
    """Start the challenge on every possible day and replay the trades that follow.
    Trailing drawdown on end-of-day balance (common, but check your firm's rules)."""
    taken = tr[tr["result"] != "skipped"]
    daily = taken.groupby("date")["pnl"].sum().clip(lower=-daily_limit).tolist()
    passed = failed = unfinished = 0
    for start in range(len(daily)):
        bal = peak = 0.0
        outcome = "unfinished"
        for p in daily[start:]:
            bal += p
            peak = max(peak, bal)
            if bal >= target:
                outcome = "pass"
                break
            if bal <= peak - drawdown:
                outcome = "fail"
                break
        passed += outcome == "pass"
        failed += outcome == "fail"
        unfinished += outcome == "unfinished"
    return dict(starts=len(daily), passed=passed, failed=failed, unfinished=unfinished)


def grid(df: pd.DataFrame, base: Settings) -> pd.DataFrame:
    rows = []
    for rm in (5, 15, 30):
        for sm in ("mid", "other_side"):
            for rr in (1.0, 1.5, 2.0):
                s = replace(base, range_minutes=rm, stop_mode=sm, rr=rr)
                rows.append(dict(range_min=rm, stop=sm, rr=rr, **summary(run(df, s))))
    return pd.DataFrame(rows)


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--refresh", action="store_true", help="download the latest data first")
    ap.add_argument("--csv", help="use a TradingView export instead of Yahoo data")
    ap.add_argument("--max-risk", type=float, default=Settings.max_risk)
    ap.add_argument("--stop", choices=["mid", "other_side"], default=Settings.stop_mode)
    ap.add_argument("--rr", type=float, default=Settings.rr)
    ap.add_argument("--range-minutes", type=int, default=Settings.range_minutes)
    ap.add_argument("--entry-end", default=Settings.entry_end)
    ap.add_argument("--grid", action="store_true", help="compare many settings, split in two halves")
    a = ap.parse_args()

    pd.set_option("display.width", 140)
    df = load_tradingview(a.csv) if a.csv else load_data(refresh=a.refresh)
    print(f"Data: {df.index.min():%Y-%m-%d} to {df.index.max():%Y-%m-%d}\n")
    s = Settings(max_risk=a.max_risk, stop_mode=a.stop, rr=a.rr,
                 range_minutes=a.range_minutes, entry_end=a.entry_end)

    if a.grid:
        days = sorted(set(df.index.date))
        cut = days[len(days) // 2]
        first, second = df[df.index.date < cut], df[df.index.date >= cut]
        print(f"FIRST HALF (pick settings here): to {cut}")
        print(grid(first, s).to_string(index=False))
        print(f"\nSECOND HALF (check they still work): from {cut}")
        print(grid(second, s).to_string(index=False))
        return

    tr = run(df, s)
    print("Settings:", s, "\n")
    print("Overall:", summary(tr), "\n")
    w, d = by_time(tr)
    print("By signal time:\n", w, "\n")
    print("By weekday:\n", d, "\n")
    print("Prop challenge replay ($2,000 trailing drawdown, $3,000 target, $1,000 daily limit):")
    print(prop_sim(tr))
    tr.to_csv(Path(__file__).with_name("trades.csv"), index=False)
    print("\nEvery trade saved to trades.csv")


if __name__ == "__main__":
    main()
