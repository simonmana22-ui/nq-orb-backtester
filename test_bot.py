"""Checks for the bot's decision logic (no network). Run: python -m pytest -q"""
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo
import bot

NY = ZoneInfo("America/New_York")
OPEN = datetime(2026, 12, 28, 9, 30, tzinfo=NY)
END = OPEN + timedelta(minutes=bot.RANGE_MINUTES)


def candles(closes, start=OPEN, hi_pad=0.2, lo_pad=0.2):
    return [{"t": start + timedelta(minutes=5 * i), "o": c, "h": c + hi_pad, "l": c - lo_pad, "c": c}
            for i, c in enumerate(closes)]


RANGE = candles([100, 101, 100.5, 99.5, 100, 100.8])          # range 99.3 - 101.2, mid 100.25


def test_waits_until_range_complete():
    assert bot.plan_trade(RANGE[:3], END, 100)["action"] == "wait"


def test_no_breakout():
    assert bot.plan_trade(RANGE + candles([100.5, 100.9], END), END, 100.6)["action"] == "none"


def test_long_breakout_bracket():
    p = bot.plan_trade(RANGE + candles([101.0, 101.5], END), END, 101.6)
    assert p["action"] == "buy"
    assert p["stop"] == 100.25                                  # middle of the range
    risk = 101.6 - 100.25
    assert abs(p["target"] - round(101.6 + bot.RR * risk, 2)) < 1e-9
    assert p["qty"] == int(min(bot.MAX_RISK / risk, bot.MAX_POSITION / 101.6))
    assert p["risk_dollars"] <= bot.MAX_RISK


def test_short_breakout():
    p = bot.plan_trade(RANGE + candles([99.0], END), END, 98.9)
    assert p["action"] == "sell" and p["stop"] == 100.25 and p["target"] < 98.9


def test_faded_breakout_is_skipped():
    p = bot.plan_trade(RANGE + candles([101.5], END), END, 100.9)
    assert p["action"] == "none" and "faded" in p["why"]


def test_breakouts_after_noon_ignored():
    late = candles([105], datetime(2026, 12, 28, 12, 5, tzinfo=NY))
    assert bot.plan_trade(RANGE + late, END, 105)["action"] == "none"


def test_reentry_needs_a_new_breakout():
    still_out = RANGE + candles([101.5, 102, 103, 103.2], END)
    exit_at = END + timedelta(minutes=12)
    assert bot.plan_trade(still_out, END, 103.2, exit_at)["action"] == "none"
    again = RANGE + candles([101.5, 102, 100.5, 101.6], END)
    p = bot.plan_trade(again, END, 101.7, exit_at)
    assert p["action"] == "buy" and p["signal_time"] == "10:15"
    flipped = RANGE + candles([101.5, 100.0, 99.0], END)
    assert bot.plan_trade(flipped, END, 98.9, END + timedelta(minutes=8))["action"] == "sell"


def fake_run(monkeypatch, n_done, equity=100_000, status="filled", position=None):
    """One run at 10:21 with n_done trades already closed at 10:12, and a new breakout at 10:15."""
    now, sent = datetime(2026, 12, 28, 10, 21, tzinfo=NY), []
    orders = [{"client_order_id": f"orb-2026-12-28-{i + 1}-buy", "status": status,
               "filled_at": "2026-12-28T15:06:00.123456789Z",
               "legs": [{"filled_at": "2026-12-28T15:12:00.123456789Z"}, {"filled_at": None}]}
              for i in range(n_done)]

    def api(method, url, body=None):
        if method == "POST":
            return sent.append(body)
        if "/clock" in url:
            return {"timestamp": now.isoformat()}
        if "/calendar" in url:
            return [{"date": "2026-12-28", "open": "09:30", "close": "16:00"}]
        if "/positions" in url:
            return position
        if "/account" in url:
            return {"equity": str(equity)}
        return orders

    monkeypatch.setattr(bot, "api", api)
    monkeypatch.setattr(bot, "bars_today", lambda *_: RANGE + candles([101.5, 102, 100.5, 101.6], END))
    monkeypatch.setattr(bot, "last_price", lambda: 101.7)
    return bot.run(), sent


def test_three_trades_a_day_then_stops(monkeypatch):
    for done in (0, 1, 2):
        out, sent = fake_run(monkeypatch, done)
        assert len(sent) == 1 and f"trade {done + 1} of 3" in out
        assert sent[0]["client_order_id"] == f"orb-2026-12-28-{done + 1}-buy"
    out, sent = fake_run(monkeypatch, 3)
    assert not sent and "All 3 trades used" in out


def test_never_two_at_once(monkeypatch):
    assert not fake_run(monkeypatch, 1, status="new")[1]
    pos = {"qty": "5", "avg_entry_price": "101", "unrealized_pl": "1"}
    assert not fake_run(monkeypatch, 1, position=pos)[1]


def test_risk_capped_by_dollars_and_account(monkeypatch):
    risk = 101.7 - 100.25
    assert int(fake_run(monkeypatch, 0)[1][0]["qty"]) == int(100 / risk)
    assert int(fake_run(monkeypatch, 0, equity=10_000)[1][0]["qty"]) == int(25 / risk)
