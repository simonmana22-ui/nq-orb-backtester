"""Download settled Kalshi 15-minute Bitcoin markets (public data, no account needed)."""
import csv, json, sys, time, urllib.request

K = "https://api.elections.kalshi.com/trade-api/v2"


def get(url):
    for attempt in range(5):
        try:
            return json.load(urllib.request.urlopen(url, timeout=60))
        except Exception as e:                         # noqa: BLE001
            if attempt == 4:
                raise
            time.sleep(2 * (attempt + 1))


if __name__ == "__main__":
    series, path = (sys.argv[1:3] + [None, None])[:2]
    series = series or "KXBTC15M"
    path = path or f"/home/user/data/{series.lower()}.csv"
    rows, cursor = [], ""
    while True:
        d = get(f"{K}/markets?series_ticker={series}&status=settled&limit=1000" + (f"&cursor={cursor}" if cursor else ""))
        for m in d.get("markets", []):
            rows.append([m["ticker"], m["open_time"], m["close_time"], m.get("floor_strike"),
                         m.get("expiration_value"), m.get("result"), m.get("volume"), m.get("last_price")])
        cursor = d.get("cursor")
        print(f"\r{len(rows)} markets", end="", flush=True)
        if not cursor or not d.get("markets"):
            break
    rows.sort(key=lambda r: r[1])
    with open(path, "w", newline="") as f:
        w = csv.writer(f)
        w.writerow(["ticker", "open_time", "close_time", "strike", "settle", "result", "volume", "last_price"])
        w.writerows(rows)
    print(f"\nsaved {path}: {rows[0][1]} to {rows[-1][1]}")
