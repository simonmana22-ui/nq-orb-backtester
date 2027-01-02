"""'Buy the dip' paper-trading bot for SPY, IWM and DIA (Alpaca PAPER account only).

Strategy, from research_mr.py (chosen on 2016-2020, held up on 2021-2026 and on funds
that played no part in choosing it):
  1. Only in an uptrend: the fund closed above its 200-day average.
  2. Buy after a sharp short dip: 2-day RSI below 15 at the close.
  3. Sell on the bounce: 2-day RSI above 70 at a close, or after 10 trading days.
  4. Every decision uses the day's close and is carried out at the NEXT open, with
     market-on-open orders. The bot runs once each evening; a late start doesn't matter
     as long as it runs before 9:28 the next morning.

    python dip_bot.py             # evening run: decide and place orders for tomorrow's open
    python dip_bot.py --dry-run   # decide, but place nothing
"""
import argparse
import math
import os
import sys
from datetime import date, datetime, timedelta, time

import pandas as pd

import bot as core          # shared Alpaca, notification and clock helpers (paper only)
from bot import NY, TRADE_API, DATA_API, api, iso, notify

SYMBOLS = os.environ.get("DIP_SYMBOLS", "SPY,IWM,DIA").split(",")
ALLOC = float(os.environ.get("DIP_ALLOC", "20000"))   # dollars put into each fund per trade
RSI_BUY, RSI_SELL, MAX_HOLD, TREND_DAYS = 15, 70, 10, 200
TAG = "dip"
OPG_BLOCKED = (time(9, 28), time(19, 0))   # Alpaca refuses market-on-open orders in this window


# ── Pure logic (no network), covered by test_dip_bot.py ─────────────────────

def indicators(closes: pd.Series) -> pd.DataFrame:
    """Same formulas as research_mr.py: Wilder RSI(2) and the 200-day average."""
    delta = closes.diff()
    up, dn = delta.clip(lower=0), -delta.clip(upper=0)
    rs = up.ewm(alpha=0.5, adjust=False).mean() / dn.ewm(alpha=0.5, adjust=False).mean()
    return pd.DataFrame({"close": closes, "rsi2": 100 - 100 / (1 + rs),
                         "sma200": closes.rolling(TREND_DAYS).mean()})


def decide(daily: pd.DataFrame, entry_day: date | None) -> dict:
    """daily: index = trading dates up to and including today, column 'close'.
    entry_day: the date we bought at the open (None if not holding).
    Returns {'action': 'buy'|'sell'|'hold'|'none', 'why': ..., 'rsi2', 'close', 'sma200'}."""
    ind = indicators(daily["close"])
    last = ind.iloc[-1]
    info = {"rsi2": float(last.rsi2), "close": float(last.close), "sma200": float(last.sma200)}
    if entry_day is not None:
        held = int((ind.index >= pd.Timestamp(entry_day)).sum()) - 1     # trading days since the entry day
        info["held"] = held
        if last.rsi2 > RSI_SELL:
            return {**info, "action": "sell", "why": f"bounced (RSI {last.rsi2:.0f} > {RSI_SELL})"}
        if held >= MAX_HOLD:
            return {**info, "action": "sell", "why": f"held {held} trading days (limit {MAX_HOLD})"}
        return {**info, "action": "hold", "why": f"waiting for the bounce (RSI {last.rsi2:.0f}, day {held})"}
    if math.isnan(last.sma200):
        return {**info, "action": "none", "why": "not enough history for the 200-day average"}
    if last.close <= last.sma200:
        return {**info, "action": "none", "why": f"not in an uptrend ({last.close:.2f} vs 200-day {last.sma200:.2f})"}
    if last.rsi2 < RSI_BUY:
        return {**info, "action": "buy", "why": f"sharp dip in an uptrend (RSI {last.rsi2:.0f} < {RSI_BUY})"}
    return {**info, "action": "none", "why": f"no dip (RSI {last.rsi2:.0f})"}


# ── Talking to Alpaca ───────────────────────────────────────────────────────

def daily_bars(sym: str, now: datetime) -> pd.DataFrame:
    start = now - timedelta(days=500)
    end = now - timedelta(minutes=16)                       # free plan: no SIP data from the last 15 min
    url = (f"{DATA_API}/v2/stocks/{sym}/bars?timeframe=1Day&adjustment=all&feed=sip&limit=10000"
           f"&start={iso(start)}&end={iso(end)}")
    rows, token = [], None
    while True:
        d = api("GET", url + (f"&page_token={token}" if token else "")) or {}
        rows += [(pd.Timestamp(b["t"][:10]), b["c"]) for b in d.get("bars") or []]
        token = d.get("next_page_token")
        if not token:
            break
    return pd.DataFrame(rows, columns=["date", "close"]).set_index("date")


def entry_day(sym: str) -> date | None:
    """Date of the open where the bot bought the shares it holds now."""
    pos = api("GET", f"{TRADE_API}/v2/positions/{sym}")
    if not pos:
        return None
    orders = api("GET", f"{TRADE_API}/v2/orders?status=closed&symbols={sym}&limit=100&direction=desc") or []
    for o in orders:
        if o.get("client_order_id", "").startswith(f"{TAG}-") and o["side"] == "buy" and o.get("filled_at"):
            return datetime.fromisoformat(o["filled_at"][:19] + "+00:00").astimezone(NY).date()
    raise SystemExit(f"Holding {sym} but no '{TAG}' buy order found: it wasn't bought by this bot, so it is left alone.")


def run_symbol(sym: str, today: date, now: datetime, dry: bool) -> str:
    open_orders = [o for o in api("GET", f"{TRADE_API}/v2/orders?status=open&symbols={sym}") or []
                   if o.get("client_order_id", "").startswith(f"{TAG}-")]
    if open_orders:
        o = open_orders[0]
        return f"{sym}: order already waiting for the open ({o['side']} {o['qty']})."
    daily = daily_bars(sym, now)
    if daily.empty or daily.index[-1].date() != today:
        raise SystemExit(f"{sym}: today's closing price isn't available yet.")
    held_since = entry_day(sym)
    d = decide(daily, held_since)
    pos = api("GET", f"{TRADE_API}/v2/positions/{sym}")
    status = ""
    if pos:
        status = (f" Holding {pos['qty']} from ${float(pos['avg_entry_price']):.2f}, "
                  f"P&L ${float(pos['unrealized_pl']):+,.2f}.")
    if d["action"] == "buy":
        qty = int(ALLOC // d["close"])
        if not dry:
            api("POST", f"{TRADE_API}/v2/orders", {"symbol": sym, "qty": str(qty), "side": "buy", "type": "market",
                "time_in_force": "opg", "client_order_id": f"{TAG}-{sym}-{today}-buy"})
        return f"{sym}: {'[dry run] would ' if dry else ''}BUY {qty} at tomorrow's open (~${qty * d['close']:,.0f}): {d['why']}."
    if d["action"] == "sell":
        if not dry:
            api("POST", f"{TRADE_API}/v2/orders", {"symbol": sym, "qty": pos["qty"], "side": "sell", "type": "market",
                "time_in_force": "opg", "client_order_id": f"{TAG}-{sym}-{today}-sell"})
        return f"{sym}: {'[dry run] would ' if dry else ''}SELL {pos['qty']} at tomorrow's open: {d['why']}.{status}"
    return f"{sym}: {d['why']}.{status}"


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--dry-run", action="store_true")
    a = ap.parse_args()
    now = datetime.now(NY)
    today = now.date()
    cal = api("GET", f"{TRADE_API}/v2/calendar?start={today}&end={today}") or []
    if not cal or cal[0]["date"] != str(today):
        print(f"{today}: market closed today. Nothing to do.")
        if not a.dry_run:
            notify("Dip bot: market closed", f"{now:%A %b %d}: no trading today, so no orders. "
                   "Back next trading day.", tags="calendar")
        return
    close_t = datetime.combine(today, time.fromisoformat(cal[0]["close"]), NY)
    if now < close_t + timedelta(minutes=20):
        raise SystemExit("Run this after the close: decisions use the day's closing prices.")
    if not a.dry_run and OPG_BLOCKED[0] <= now.time() < OPG_BLOCKED[1]:
        raise SystemExit("Alpaca only accepts market-on-open orders from 19:00 to 09:28 New York time; run it after 19:00.")
    lines, problems = [], []
    for sym in SYMBOLS:
        try:
            lines.append(run_symbol(sym, today, now, a.dry_run))
        except SystemExit as e:
            problems.append(str(e))
    acct = api("GET", f"{TRADE_API}/v2/account")
    footer = f"Paper equity ${float(acct['equity']):,.2f}."
    text = "\n".join(lines + problems + [footer])
    print(f"{now:%a %b %d %H:%M} ET | buy-the-dip bot {'(dry run)' if a.dry_run else ''}\n{text}")
    if not a.dry_run:
        acted = any((" BUY " in l or " SELL " in l) for l in lines)
        notify("Dip bot: " + ("ERROR" if problems else "orders for the open" if acted else "nothing to do"),
               text, tags="warning" if problems else "shopping_cart" if acted else "zzz",
               priority="high" if problems else "default")
    if problems:
        sys.exit(1)


if __name__ == "__main__":
    main()
