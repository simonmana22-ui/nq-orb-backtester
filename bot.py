"""Opening range breakout bot for QQQ on an Alpaca PAPER account (fake money).

Run it a few times a day (a Claude scheduled task does this). Each run looks at the
account and the market and does whatever is due, so it is safe to run at any time:

  before the range is complete   -> does nothing
  entry window, trades left      -> if price has broken out of the range and is still
                                    outside it, buys/sells with a bracket order: the stop
                                    and target sit at Alpaca, so the trade closes itself.
                                    Up to MAX_TRADES a day, one at a time; after a trade
                                    closes, the next one needs a NEW breakout
  after FLAT_TIME                -> closes any open QQQ position and cancels its orders

Keys: sent as headers. In a Claude cloud session the network proxy fills in the real keys,
so the placeholders below are fine. Elsewhere, set ALPACA_KEY_ID and ALPACA_SECRET_KEY.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import urllib.error
import urllib.request
from datetime import datetime, time, timedelta
from zoneinfo import ZoneInfo

# ── Settings ────────────────────────────────────────────────────────────────
SYMBOL = "QQQ"
RANGE_MINUTES = 30          # opening range 9:30-10:00 (did best in the NQ backtest)
ENTRY_END = time(12, 0)     # only breakouts before noon count
LAST_ENTRY_RUN = time(12, 30)  # a check up to 12:30 may still act on them
FLAT_TIME = time(15, 45)    # close anything still open from here on
STOP_MODE = "mid"           # "mid" = middle of the range, "other_side" = far side
RR = 1.5                    # target = 1.5 x the risk
MAX_TRADES = 3              # per day, never more than one open at a time
MAX_RISK = 100.0            # dollars risked per trade (3 trades = $300 a day at most)
MAX_RISK_PCT = 0.0025       # ...and never more than 0.25% of the account, so the size
                            # shrinks after losses and the money lasts
MAX_POSITION = 50_000.0     # never hold more than this many dollars of QQQ (or the account)

NY = ZoneInfo("America/New_York")
TRADE_API = "https://paper-api.alpaca.markets"   # paper only, on purpose
DATA_API = "https://data.alpaca.markets"
HEADERS = {
    "APCA-API-KEY-ID": os.environ.get("ALPACA_KEY_ID", "proxy-injected"),
    "APCA-API-SECRET-KEY": os.environ.get("ALPACA_SECRET_KEY", "proxy-injected"),
}


def api(method: str, url: str, body: dict | None = None):
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(url, data=data, method=method,
                                 headers={**HEADERS, "Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            raw = r.read()
            return json.loads(raw) if raw else None
    except urllib.error.HTTPError as e:
        if e.code == 404:
            return None
        raise SystemExit(f"Alpaca error {e.code} on {method} {url}: {e.read().decode()[:300]}")


# ── Market data ─────────────────────────────────────────────────────────────

def bars_today(day_open: datetime, now: datetime) -> list[dict]:
    """Completed 5-minute candles since the open (IEX feed: free and real time)."""
    start = day_open.astimezone(ZoneInfo("UTC")).strftime("%Y-%m-%dT%H:%M:%SZ")
    url = (f"{DATA_API}/v2/stocks/{SYMBOL}/bars?timeframe=5Min&feed=iex&limit=1000"
           f"&adjustment=raw&start={start}")
    bars = (api("GET", url) or {}).get("bars") or []
    out = []
    for b in bars:
        t = datetime.fromisoformat(b["t"].replace("Z", "+00:00")).astimezone(NY)
        if t + timedelta(minutes=5) <= now:          # only finished candles
            out.append({"t": t, "o": b["o"], "h": b["h"], "l": b["l"], "c": b["c"]})
    return out


def last_price() -> float:
    q = api("GET", f"{DATA_API}/v2/stocks/{SYMBOL}/trades/latest?feed=iex")
    return float(q["trade"]["p"])


# ── Decisions ───────────────────────────────────────────────────────────────

def last_exit(orders: list[dict]) -> datetime | None:
    """When today's latest trade finished, from the bot's own orders and their stop/target legs."""
    times = [o[k] for parent in orders for o in [parent, *(parent.get("legs") or [])]
             for k in ("filled_at", "canceled_at", "expired_at", "failed_at") if o.get(k)]
    # whole seconds are enough, and Alpaca's nanoseconds don't parse on every Python
    return max((datetime.fromisoformat(t[:19] + "+00:00").astimezone(NY) for t in times), default=None)


def plan_trade(bars: list[dict], range_end: datetime, price: float,
               after_exit: datetime | None = None, max_risk: float = MAX_RISK,
               max_position: float = MAX_POSITION) -> dict:
    """Pure logic, no network: decide what to do from today's candles and the price now.

    after_exit: when today's previous trade closed. If set, only a new breakout counts: a
    candle that finished after that and closed outside the range when the one before was inside.
    """
    rng = [b for b in bars if b["t"] < range_end]
    if len(rng) < RANGE_MINUTES // 5:
        return {"action": "wait", "why": "opening range not complete yet"}
    hi, lo = max(b["h"] for b in rng), min(b["l"] for b in rng)
    mid = (hi + lo) / 2
    after = [b for b in bars if b["t"] >= range_end and b["t"].time() < ENTRY_END]
    if after_exit is None:
        sig = next((b for b in after if b["c"] > hi or b["c"] < lo), None)
    else:
        fresh = [b for prev, b in zip([rng[-1], *after], after)
                 if b["t"] + timedelta(minutes=5) > after_exit
                 and ((b["c"] > hi and prev["c"] <= hi) or (b["c"] < lo and prev["c"] >= lo))]
        sig = fresh[-1] if fresh else None
    info = {"range_high": hi, "range_low": lo}
    if sig is None:
        return {**info, "action": "none", "why": "no breakout yet" if after_exit is None else "no new breakout since the last trade"}
    side = "buy" if sig["c"] > hi else "sell"
    info["signal_time"] = sig["t"].strftime("%H:%M")
    still_out = price > hi if side == "buy" else price < lo
    if not still_out:
        return {**info, "action": "none", "why": f"breakout at {info['signal_time']} has faded back into the range"}
    stop = mid if STOP_MODE == "mid" else (lo if side == "buy" else hi)
    risk = (price - stop) if side == "buy" else (stop - price)
    if risk <= 0:
        return {**info, "action": "none", "why": "price is past the stop already"}
    qty = int(min(max_risk / risk, max_position / price))
    if qty < 1:
        return {**info, "action": "none", "why": f"1 share would risk ${risk:.2f}, over the ${max_risk:.0f} limit"}
    target = price + RR * risk if side == "buy" else price - RR * risk
    return {**info, "action": side, "qty": qty, "entry": round(price, 2),
            "stop": round(stop, 2), "target": round(target, 2),
            "risk_dollars": round(qty * risk, 2)}


# ── One run ─────────────────────────────────────────────────────────────────

def run(dry_run: bool = False) -> str:
    clock = api("GET", f"{TRADE_API}/v2/clock")
    now = datetime.fromisoformat(clock["timestamp"]).astimezone(NY)
    today = now.date().isoformat()
    cal = api("GET", f"{TRADE_API}/v2/calendar?start={today}&end={today}") or []
    if not cal or cal[0]["date"] != today:
        return f"{today}: market closed today. Nothing to do."
    day_open = datetime.fromisoformat(f"{today}T{cal[0]['open']}").replace(tzinfo=NY)
    day_close = datetime.fromisoformat(f"{today}T{cal[0]['close']}").replace(tzinfo=NY)
    flat_at = min(datetime.combine(now.date(), FLAT_TIME, NY), day_close - timedelta(minutes=15))
    range_end = day_open + timedelta(minutes=RANGE_MINUTES)

    position = api("GET", f"{TRADE_API}/v2/positions/{SYMBOL}")
    acct = api("GET", f"{TRADE_API}/v2/account")
    header = f"{now:%a %b %d %H:%M} ET | paper equity ${float(acct['equity']):,.2f}"

    if now < day_open:
        return f"{header}\nMarket not open yet."
    if now >= flat_at:
        if position:
            if not dry_run:
                api("DELETE", f"{TRADE_API}/v2/orders")
                api("DELETE", f"{TRADE_API}/v2/positions/{SYMBOL}")
            return (f"{header}\nEnd of day: closed {position['qty']} {SYMBOL} "
                    f"(open P&L was ${float(position['unrealized_pl']):,.2f}).")
        return f"{header}\nEnd of day: no open position."

    if position:
        return (f"{header}\nIn a trade: {position['qty']} {SYMBOL} from ${float(position['avg_entry_price']):.2f}, "
                f"P&L ${float(position['unrealized_pl']):,.2f}. Stop and target are working at Alpaca.")

    after = day_open.astimezone(ZoneInfo("UTC")).strftime("%Y-%m-%dT%H:%M:%SZ")
    todays = api("GET", f"{TRADE_API}/v2/orders?status=all&symbols={SYMBOL}&after={after}&nested=true") or []
    mine = [o for o in todays if o.get("client_order_id", "").startswith(f"orb-{today}")]
    done = len(mine)
    if done >= MAX_TRADES:
        return f"{header}\nAll {MAX_TRADES} trades used today. Done."
    if any(o.get("status") not in ("filled", "canceled", "expired", "rejected") for o in mine):
        return f"{header}\nAn earlier order is still being worked. Nothing to do."
    if now.time() >= LAST_ENTRY_RUN:
        return f"{header}\nPast the entry window. Trades today: {done}."

    equity = float(acct["equity"])
    p = plan_trade(bars_today(day_open, now), range_end, last_price(), last_exit(mine),
                   max_risk=min(MAX_RISK, equity * MAX_RISK_PCT),
                   max_position=min(MAX_POSITION, equity))
    if p["action"] in ("wait", "none"):
        rng = f" Range {p['range_low']:.2f}-{p['range_high']:.2f}." if "range_high" in p else ""
        return f"{header}\nNo trade: {p['why']}.{rng}"

    order = {
        "symbol": SYMBOL, "qty": str(p["qty"]), "side": p["action"], "type": "market",
        "time_in_force": "day", "order_class": "bracket",
        "take_profit": {"limit_price": f"{p['target']:.2f}"},
        "stop_loss": {"stop_price": f"{p['stop']:.2f}"},
        "client_order_id": f"orb-{today}-{done + 1}-{p['action']}",
    }
    if not dry_run:
        api("POST", f"{TRADE_API}/v2/orders", order)
    word = "BOUGHT" if p["action"] == "buy" else "SHORTED"
    return (f"{header}\n{'[dry run] would have ' if dry_run else ''}{word} {p['qty']} {SYMBOL} at about ${p['entry']}"
            f" (breakout at {p['signal_time']}, trade {done + 1} of {MAX_TRADES} today).\nStop ${p['stop']}, target ${p['target']}, "
            f"risking about ${p['risk_dollars']}. Range {p['range_low']:.2f}-{p['range_high']:.2f}.")


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--dry-run", action="store_true", help="decide, but place and close nothing")
    print(run(dry_run=ap.parse_args().dry_run))
    sys.stdout.flush()
