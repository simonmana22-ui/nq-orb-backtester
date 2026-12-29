"""Download QQQ 5-minute candles (regular hours) from Alpaca into a CSV the backtester reads."""
import csv, json, sys, urllib.request, urllib.error
from datetime import datetime
from zoneinfo import ZoneInfo

NY = ZoneInfo("America/New_York")
H = {"APCA-API-KEY-ID": "proxy-injected", "APCA-API-SECRET-KEY": "proxy-injected"}


def fetch(symbol, start, end, feed):
    url = (f"https://data.alpaca.markets/v2/stocks/{symbol}/bars?timeframe=5Min&adjustment=split"
           f"&feed={feed}&limit=10000&start={start}&end={end}")
    token, out = None, []
    while True:
        u = url + (f"&page_token={token}" if token else "")
        d = json.load(urllib.request.urlopen(urllib.request.Request(u, headers=H), timeout=60))
        out += d.get("bars") or []
        token = d.get("next_page_token")
        if not token:
            return out


if __name__ == "__main__":
    symbol, start, end, feed, path = sys.argv[1:6]
    bars = fetch(symbol, start, end, feed)
    with open(path, "w", newline="") as f:
        w = csv.writer(f)
        w.writerow(["time", "open", "high", "low", "close", "volume"])
        n = 0
        for b in bars:
            t = datetime.fromisoformat(b["t"].replace("Z", "+00:00")).astimezone(NY)
            if (t.hour, t.minute) >= (9, 30) and t.hour < 16:
                w.writerow([t.isoformat(), b["o"], b["h"], b["l"], b["c"], b["v"]]); n += 1
    print(f"{n} candles, {bars[0]['t']} to {bars[-1]['t']}")
