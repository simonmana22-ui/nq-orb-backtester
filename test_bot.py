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
