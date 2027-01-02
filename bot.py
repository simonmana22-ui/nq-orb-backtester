"""5-minute opening range breakout bot, trading WITH the trend, on an Alpaca PAPER account.

The strategy (it held up on 2023-2026 QQQ data it was never tuned on; see research.py):
  1. Trend: long-only today if yesterday's close is above its 20-day average, else short-only.
  2. Opening range: high and low of the first 5-minute candle (9:30-9:35).
  3. Signal: the first 5-minute candle before 11:30 that CLOSES outside the range. If it
     broke out in the trend's direction, enter right away at market; if not, no trade today.
  4. Stop: 10% of the stock's average daily range (last 14 days) from the entry. No target:
     the winners are left to run. Anything still open is closed at 15:45.
  5. One trade a day. Size: risk MAX_RISK dollars (or less if the account is small).

Two ways to run it:
  python bot.py --watch   start before 9:35; watches each 5-minute candle until it trades or
                          11:30, then exits. Prints how late it started, since the edge is in
                          acting within minutes of the open.
  python bot.py           one check: reports, and from 15:45 on closes any open position.
  Add --dry-run to either to decide without placing or closing anything.

Keys: sent as headers. In a Claude cloud session the network proxy fills in the real keys,
so the placeholders are fine. Elsewhere, set ALPACA_KEY_ID and ALPACA_SECRET_KEY.
"""
from __future__ import annotations

import argparse
import json
import math
import os
import sys
import time as clock
import urllib.error
import urllib.request
from datetime import date, datetime, time, timedelta
from zoneinfo import ZoneInfo

# ── Settings ────────────────────────────────────────────────────────────────
SYMBOL = os.environ.get("BOT_SYMBOL", "QQQ")
RANGE_MINUTES = 5            # opening range = the first 5-minute candle
ENTRY_END = time(11, 30)     # no new trade from 11:30
FLAT_TIME = time(15, 45)     # close anything still open from here on
STOP_ADR = 0.10              # stop distance = 10% of the average daily range
ADR_DAYS, SMA_DAYS = 14, 20  # lookbacks for the average daily range and the trend
MAX_RISK = 100.0             # dollars risked per trade
MAX_RISK_PCT = 0.0025        # ...and never more than 0.25% of the account
MAX_POSITION = 100_000.0     # never hold more than this many dollars (or the account's equity)
PLANNED_START = time(9, 33)  # when the scheduled run is meant to begin, to measure lateness
NTFY_TOPIC = os.environ.get("NTFY_TOPIC", "")   # phone notifications via ntfy.sh; empty = off

NY, UTC = ZoneInfo("America/New_York"), ZoneInfo("UTC")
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
    for attempt in range(3):
        try:
            with urllib.request.urlopen(req, timeout=30) as r:
                raw = r.read()
                return json.loads(raw) if raw else None
        except urllib.error.HTTPError as e:
            if e.code == 404:
                return None
            if e.code >= 500 and attempt < 2:
                clock.sleep(3)
                continue
            raise SystemExit(f"Alpaca error {e.code} on {method} {url}: {e.read().decode()[:300]}")
        except (urllib.error.URLError, TimeoutError):
            if attempt == 2:
                raise
            clock.sleep(3)


def notify(title: str, message: str, tags: str = "chart_with_upwards_trend", priority: str = "default"):
    """Send a phone notification through ntfy.sh. Never stops the bot if it fails."""
    if not NTFY_TOPIC:
        return False
    req = urllib.request.Request(f"https://ntfy.sh/{NTFY_TOPIC}", data=message.encode(), method="POST",
                                 headers={"Title": title, "Tags": tags, "Priority": priority})
    for attempt in range(3):
        try:
            urllib.request.urlopen(req, timeout=15).read()
            return True
        except Exception as e:                               # noqa: BLE001 - a notification is never worth a crash
            if attempt == 2:
                print(f"(notification not sent: {e})", flush=True)
                return False
            clock.sleep(10 * (attempt + 1))


def iso(t: datetime) -> str:
    return t.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def get_bars(start: datetime, end: datetime | None, feed: str) -> list[dict]:
    """5-minute candles, regular hours only, New York time."""
    url = (f"{DATA_API}/v2/stocks/{SYMBOL}/bars?timeframe=5Min&adjustment=split&feed={feed}"
           f"&limit=10000&start={iso(start)}" + (f"&end={iso(end)}" if end else ""))
    out, token = [], None
    while True:
        d = api("GET", url + (f"&page_token={token}" if token else "")) or {}
        for b in d.get("bars") or []:
            t = datetime.fromisoformat(b["t"].replace("Z", "+00:00")).astimezone(NY)
            if time(9, 30) <= t.time() < time(16, 0):
                out.append({"t": t, "o": b["o"], "h": b["h"], "l": b["l"], "c": b["c"]})
        token = d.get("next_page_token")
        if not token:
            return out


# ── Pure logic (no network), covered by test_bot.py ─────────────────────────

def daily_context(hist: list[dict], today: date) -> dict | None:
    """Trend and average daily range from earlier full days (half days skipped, as in research.py)."""
    days: dict[date, list[dict]] = {}
    for b in hist:
        if b["t"].date() < today:
            days.setdefault(b["t"].date(), []).append(b)
    full = [days[d] for d in sorted(days) if len(days[d]) >= 70]
    if len(full) < max(ADR_DAYS, SMA_DAYS):
        return None
    closes = [d[-1]["c"] for d in full]
    adr = sum(max(b["h"] for b in d) - min(b["l"] for b in d) for d in full[-ADR_DAYS:]) / ADR_DAYS
    sma = sum(closes[-SMA_DAYS:]) / SMA_DAYS
    return {"prev_close": closes[-1], "sma": sma, "adr": adr, "side": "buy" if closes[-1] > sma else "sell"}


def find_signal(bars: list[dict], day_open: datetime, side: str, now: datetime) -> dict:
    """Look at today's FINISHED candles. Returns the range and, if any, the signal candle."""
    done = [b for b in bars if b["t"] + timedelta(minutes=5) <= now]
    range_end = day_open + timedelta(minutes=RANGE_MINUTES)
    rng = [b for b in done if b["t"] < range_end]
    if len(rng) < RANGE_MINUTES // 5:
        return {"status": "wait", "why": "opening range not complete yet"}
    hi, lo = max(b["h"] for b in rng), min(b["l"] for b in rng)
    for b in done:
        if b["t"] < range_end or b["t"].time() >= ENTRY_END:
            continue
        if b["c"] > hi or b["c"] < lo:
            # the FIRST close outside the range decides the day, as in research.py:
            # if it goes against the trend, there is no trade today
            if (b["c"] > hi) == (side == "buy"):
                return {"status": "signal", "range_high": hi, "range_low": lo, "signal_time": b["t"]}
            return {"status": "skip", "range_high": hi, "range_low": lo,
                    "why": f"first breakout ({b['t']:%H:%M}) went against the trend, so no trade today"}
    return {"status": "none", "range_high": hi, "range_low": lo,
            "why": f"no close outside {lo:.2f}-{hi:.2f} yet"}


def size_trade(side: str, price: float, adr: float, equity: float) -> dict:
    """Shares to buy. The risk depends only on the stop DISTANCE, which is fixed, so the
    size is right whatever price the order fills at; the price only matters for the cap."""
    stop_dist = STOP_ADR * adr
    risk_budget = min(MAX_RISK, equity * MAX_RISK_PCT)
    qty = int(min(risk_budget / stop_dist, min(MAX_POSITION, equity) / price))
    return {"qty": qty, "stop_dist": stop_dist, "stop": stop_from_fill(side, price, stop_dist),
            "risk_dollars": round(qty * stop_dist, 2)}


def stop_from_fill(side: str, fill: float, stop_dist: float) -> float:
    """Stop measured from the ACTUAL fill, as in research.py (entry - 10% of the daily range).
    Rounded to the cent on the side that keeps the risk at or under the plan."""
    if side == "buy":
        return math.ceil(round((fill - stop_dist) * 100, 6)) / 100
    return math.floor(round((fill + stop_dist) * 100, 6)) / 100


# ── Talking to Alpaca ───────────────────────────────────────────────────────

class Day:
    def __init__(self):
        c = api("GET", f"{TRADE_API}/v2/clock")
        self.now = datetime.fromisoformat(c["timestamp"]).astimezone(NY)
        today = self.now.date().isoformat()
        cal = api("GET", f"{TRADE_API}/v2/calendar?start={today}&end={today}") or []
        self.open_today = bool(cal) and cal[0]["date"] == today
        if self.open_today:
            self.open = datetime.fromisoformat(f"{today}T{cal[0]['open']}").replace(tzinfo=NY)
            self.close = datetime.fromisoformat(f"{today}T{cal[0]['close']}").replace(tzinfo=NY)
            self.flat_at = min(datetime.combine(self.now.date(), FLAT_TIME, NY),
                               self.close - timedelta(minutes=15))
        self.today = today

    def refresh(self):
        c = api("GET", f"{TRADE_API}/v2/clock")
        self.now = datetime.fromisoformat(c["timestamp"]).astimezone(NY)


def account_line(now: datetime) -> str:
    a = api("GET", f"{TRADE_API}/v2/account")
    return f"{now:%a %b %d %H:%M} ET | {SYMBOL} | paper equity ${float(a['equity']):,.2f}", float(a["equity"])


def traded_today(d: Day) -> bool:
    orders = api("GET", f"{TRADE_API}/v2/orders?status=all&symbols={SYMBOL}&after={iso(d.open)}") or []
    return any(o.get("client_order_id", "").startswith(f"orb5-{d.today}") for o in orders)


def try_enter(d: Day, ctx: dict, dry_run: bool) -> tuple[bool, str]:
    """One look at the market. Returns (finished_for_the_day, message)."""
    if api("GET", f"{TRADE_API}/v2/positions/{SYMBOL}") or traded_today(d):
        return True, "Already traded today (one trade a day)."
    if d.now.time() >= ENTRY_END:
        return True, f"No trade today: no breakout in the trend's direction before {ENTRY_END:%H:%M}."
    if d.now < d.open + timedelta(minutes=RANGE_MINUTES):
        return False, "waiting for the opening range to finish"
    bars = get_bars(d.open, None, "iex")
    s = find_signal(bars, d.open, ctx["side"], d.now)
    if s["status"] == "skip":
        return True, f"No trade today: {s['why']}."
    if s["status"] != "signal":
        return False, s["why"]
    price = float(api("GET", f"{DATA_API}/v2/stocks/{SYMBOL}/trades/latest?feed=iex")["trade"]["p"])
    line, equity = account_line(d.now)
    t = size_trade(ctx["side"], price, ctx["adr"], equity)
    if t["qty"] < 1:
        return True, f"Signal, but not even 1 share fits the ${MAX_RISK:.0f} risk limit."
    late = (d.now - s["signal_time"] - timedelta(minutes=5)).total_seconds() / 60
    word = "BOUGHT" if ctx["side"] == "buy" else "SHORTED"
    if dry_run:
        return True, (f"[dry run] would have {word} {t['qty']} {SYMBOL} at about ${price:.2f}, stop about "
                      f"${t['stop']:.2f}. Breakout candle {s['signal_time']:%H:%M}, {late:.0f} min ago.")
    fill, qty, stop = place_entry(d, ctx["side"], t["qty"], t["stop_dist"])
    return True, (f"{word} {qty} {SYMBOL} at ${fill:.2f} (last price before the order ${price:.2f}). "
                  f"Breakout candle {s['signal_time']:%H:%M}, acted {late:.0f} min after it closed. "
                  f"Stop ${stop:.2f}, set from the actual fill (risk ${qty * abs(fill - stop):.0f}); "
                  f"no target: held until stopped or 15:45.")


def place_entry(d: Day, side: str, qty: int, stop_dist: float) -> tuple[float, int, float]:
    """Market order, wait for the fill, then place the stop measured from the real fill price.
    If the stop can't be placed, close the position at once rather than hold it unprotected."""
    o = api("POST", f"{TRADE_API}/v2/orders", {
        "symbol": SYMBOL, "qty": str(qty), "side": side, "type": "market", "time_in_force": "day",
        "client_order_id": f"orb5-{d.today}-{side}"})
    for _ in range(60):                                       # up to ~30 s; a QQQ market order fills in well under 1 s
        o = api("GET", f"{TRADE_API}/v2/orders/{o['id']}")
        if o["status"] in ("filled", "canceled", "expired", "rejected"):
            break
        clock.sleep(0.5)
    if o["status"] != "filled":
        if o["status"] not in ("canceled", "expired", "rejected"):
            api("DELETE", f"{TRADE_API}/v2/orders/{o['id']}")
            o = api("GET", f"{TRADE_API}/v2/orders/{o['id']}")
    filled = int(float(o.get("filled_qty") or 0))
    if filled < 1:
        raise SystemExit(f"Entry order did not fill (status {o['status']}). No position was opened.")
    fill = float(o["filled_avg_price"])
    stop = stop_from_fill(side, fill, stop_dist)
    exit_side = "sell" if side == "buy" else "buy"
    try:
        api("POST", f"{TRADE_API}/v2/orders", {
            "symbol": SYMBOL, "qty": str(filled), "side": exit_side, "type": "stop",
            "stop_price": f"{stop:.2f}", "time_in_force": "day", "client_order_id": f"orb5-{d.today}-stop"})
    except SystemExit as e:                                   # e.g. price already beyond the stop
        api("DELETE", f"{TRADE_API}/v2/positions/{SYMBOL}")
        raise SystemExit(f"Could not place the stop ({e}); closed the position right away to stay safe.")
    return fill, filled, stop


def day_summary(d: Day) -> str:
    """Today's trade from Alpaca's own records, plus the account's change on the day."""
    orders = api("GET", f"{TRADE_API}/v2/orders?status=all&symbols={SYMBOL}&after={iso(d.open)}&nested=true") or []
    fills = [o for parent in orders for o in [parent, *(parent.get("legs") or [])]
             if o.get("status") in ("filled", "partially_filled") and float(o.get("filled_qty") or 0) > 0]
    acct = api("GET", f"{TRADE_API}/v2/account")
    day_pl = float(acct["equity"]) - float(acct["last_equity"])
    if not fills:
        trade = "No trade today."
    else:
        fills.sort(key=lambda o: o["filled_at"])
        legs = [f"{o['side']} {int(float(o['filled_qty']))} at ${float(o['filled_avg_price']):.2f} "
                f"({datetime.fromisoformat(o['filled_at'][:19] + '+00:00').astimezone(NY):%H:%M})" for o in fills]
        trade = "Trade: " + ", then ".join(legs) + "."
    return f"{trade} Account P&L today (both bots) ${day_pl:+,.2f}. Paper equity ${float(acct['equity']):,.2f}."


def flatten(d: Day, dry_run: bool) -> str:
    pos = api("GET", f"{TRADE_API}/v2/positions/{SYMBOL}")
    if not pos:
        return "End of day: no open position."
    if not dry_run:
        for o in api("GET", f"{TRADE_API}/v2/orders?status=open&symbols={SYMBOL}") or []:
            api("DELETE", f"{TRADE_API}/v2/orders/{o['id']}")
        api("DELETE", f"{TRADE_API}/v2/positions/{SYMBOL}")
    return (f"End of day: {'[dry run] would close' if dry_run else 'closed'} {pos['qty']} {SYMBOL} "
            f"from ${float(pos['avg_entry_price']):.2f}, P&L ${float(pos['unrealized_pl']):,.2f}.")


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--watch", action="store_true", help="watch the morning until a trade or 11:30")
    ap.add_argument("--dry-run", action="store_true", help="decide, but place and close nothing")
    ap.add_argument("--test-notify", action="store_true", help="send a test phone notification and exit")
    a = ap.parse_args()
    if a.test_notify:
        if not NTFY_TOPIC:
            raise SystemExit("NTFY_TOPIC is not set, so there is nowhere to send notifications.")
        ok = notify(f"{SYMBOL} bot: test", "Notifications work. You'll hear from the bot after each trade "
                    "decision and when it closes a trade.", tags="white_check_mark")
        print(f"Test notification {'sent to' if ok else 'FAILED for'} ntfy topic {NTFY_TOPIC}.")
        return
    try:
        run(a)
    except BaseException as e:                               # report crashes and Alpaca errors too
        if not a.dry_run and not isinstance(e, KeyboardInterrupt):
            notify(f"{SYMBOL} bot: ERROR", str(e)[:500] or type(e).__name__, tags="warning", priority="high")
        raise


def run(a):

    d = Day()
    header, _ = account_line(d.now)
    print(header, flush=True)
    if not d.open_today:
        print("Market closed today. Nothing to do.")
        if a.watch and not a.dry_run:                        # say so, so a quiet holiday doesn't look like a failure
            notify(f"{SYMBOL} bot: market closed", f"{d.now:%A %b %d}: the stock market is closed today "
                   "(holiday or weekend). No trading; the bot will run again next trading day.", tags="calendar")
        return
    if d.now >= d.flat_at:
        msg = flatten(d, a.dry_run)
        print(msg)
        if not a.dry_run:
            summary = day_summary(d)
            print(summary)
            notify(f"{SYMBOL} bot: end of day", f"{msg}\n{summary}", tags="checkered_flag")
        return
    if d.now < d.open - timedelta(minutes=10) and not a.watch:
        print("Market not open yet.")
        return

    pos = api("GET", f"{TRADE_API}/v2/positions/{SYMBOL}")
    if pos and not a.watch:
        print(f"In a trade: {pos['qty']} {SYMBOL} from ${float(pos['avg_entry_price']):.2f}, "
              f"P&L ${float(pos['unrealized_pl']):,.2f}. The stop is working at Alpaca.")
        return

    # free data plans can't ask for the last 15 minutes of consolidated (SIP) data
    hist = get_bars(d.open - timedelta(days=45), min(d.open, d.now) - timedelta(minutes=16), "sip")
    ctx = daily_context(hist, d.now.date())
    if ctx is None:
        print("Not enough history to compute the trend and daily range.")
        return
    planned = datetime.combine(d.now.date(), PLANNED_START, NY)
    late_line = f"Started {max(0, (d.now - planned).total_seconds() / 60):.0f} min after the planned {PLANNED_START:%H:%M}."
    print(f"Started {max(0, (d.now - planned).total_seconds() / 60):.0f} min after the planned {PLANNED_START:%H:%M}. "
          f"Trend: {'UP (long only)' if ctx['side'] == 'buy' else 'DOWN (short only)'}; "
          f"yesterday {ctx['prev_close']:.2f} vs 20-day avg {ctx['sma']:.2f}; avg daily range ${ctx['adr']:.2f}.",
          flush=True)

    while True:
        done, msg = try_enter(d, ctx, a.dry_run)
        if done or not a.watch:
            print(msg)
            if a.watch and not a.dry_run:
                traded = msg.startswith(("BOUGHT", "SHORTED"))
                notify(f"{SYMBOL} bot: {msg.split(' ')[0] if traded else 'no trade today'}",
                       f"{msg}\n{late_line}", tags="moneybag" if traded else "zzz")
            return
        # sleep until just after the next 5-minute candle finishes
        nxt = d.now.replace(second=0, microsecond=0)
        nxt += timedelta(minutes=5 - nxt.minute % 5, seconds=20)
        if d.now < d.open:
            nxt = d.open + timedelta(minutes=RANGE_MINUTES, seconds=20)
        print(f"{d.now:%H:%M} {msg}; next look {nxt:%H:%M:%S}", flush=True)
        clock.sleep(max(5, (nxt - d.now).total_seconds()))
        d.refresh()


if __name__ == "__main__":
    main()
    sys.stdout.flush()
