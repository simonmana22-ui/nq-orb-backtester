"""Checks for the bot's decision logic (no network). Run: python -m pytest -q"""
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo
import bot

NY = ZoneInfo("America/New_York")
OPEN = datetime(2026, 12, 28, 9, 30, tzinfo=NY)


def day(d: date, closes, hi_pad=1.0, lo_pad=1.0, n=78):
    start = datetime(d.year, d.month, d.day, 9, 30, tzinfo=NY)
    return [{"t": start + timedelta(minutes=5 * i), "o": c, "h": c + hi_pad, "l": c - lo_pad, "c": c}
            for i, c in enumerate((closes * n)[:n])]


def history(final_closes):
    """One full day per price, oldest first, every day's range = 2 + 0 = 2.0 (hi_pad + lo_pad)."""
    out, d = [], date(2026, 11, 1)
    for p in final_closes:
        out += day(d, [p])
        d += timedelta(days=1)
    return out


def test_trend_and_adr():
    ctx = bot.daily_context(history([100] * 19 + [110]), date(2026, 12, 28))
    assert ctx["side"] == "buy" and abs(ctx["adr"] - 2.0) < 1e-9 and abs(ctx["sma"] - 100.5) < 1e-9
    ctx = bot.daily_context(history([100] * 19 + [90]), date(2026, 12, 28))
    assert ctx["side"] == "sell"


def test_half_days_and_today_are_ignored():
    h = history([100] * 20) + day(date(2026, 12, 28), [500])            # today must not count
    h += day(date(2026, 11, 30), [999], n=40)                          # a half day must not count
    assert abs(bot.daily_context(h, date(2026, 12, 28))["prev_close"] - 100) < 1e-9


def test_not_enough_history():
    assert bot.daily_context(history([100] * 10), date(2026, 12, 28)) is None


def bars(closes):
    return [{"t": OPEN + timedelta(minutes=5 * i), "o": c, "h": c + 0.5, "l": c - 0.5, "c": c}
            for i, c in enumerate(closes)]                             # first candle: range 99.5-100.5


def test_waits_for_first_candle_to_finish():
    assert bot.find_signal(bars([100]), OPEN, "buy", OPEN + timedelta(minutes=4))["status"] == "wait"


def test_long_signal_needs_close_above_range_high():
    b = bars([100, 100.4, 100.9])
    assert bot.find_signal(b, OPEN, "buy", OPEN + timedelta(minutes=10))["status"] == "none"
    s = bot.find_signal(b, OPEN, "buy", OPEN + timedelta(minutes=15))
    assert s["status"] == "signal" and s["signal_time"] == OPEN + timedelta(minutes=10)


def test_trend_direction_only():
    b = bars([100, 99.0])                                              # breaks DOWN
    assert bot.find_signal(b, OPEN, "buy", OPEN + timedelta(minutes=10))["status"] == "skip"
    assert bot.find_signal(b, OPEN, "sell", OPEN + timedelta(minutes=10))["status"] == "signal"


def test_first_breakout_against_trend_ends_the_day():
    b = bars([100, 99.0, 100, 101.5])                                  # down first, then up
    assert bot.find_signal(b, OPEN, "buy", OPEN + timedelta(minutes=20))["status"] == "skip"


def test_unfinished_candle_is_not_a_signal():
    assert bot.find_signal(bars([100, 101]), OPEN, "buy", OPEN + timedelta(minutes=8))["status"] == "none"


def test_no_signal_after_entry_end():
    b = bars([100] + [100] * 23 + [105])                               # candle at 11:30 breaks out
    assert b[-1]["t"].time() == bot.ENTRY_END
    assert bot.find_signal(b, OPEN, "buy", OPEN + timedelta(hours=3))["status"] == "none"


def test_sizing_risk_and_stop():
    t = bot.size_trade("buy", 600.0, adr=8.0, equity=100_000)        # stop 0.8 away
    assert t["stop"] == 599.2 and t["qty"] == 125 and t["risk_dollars"] <= bot.MAX_RISK
    t = bot.size_trade("sell", 600.0, adr=8.0, equity=100_000)
    assert t["stop"] == 600.8


def test_stop_follows_the_real_fill_and_keeps_risk_on_plan():
    # today's trade: quote 678.85 but filled at 679.13641; stop must move up with the fill
    stop = bot.stop_from_fill("buy", 679.13641, 1.27)
    assert stop == 677.87 and (679.13641 - stop) <= 1.27
    stop = bot.stop_from_fill("sell", 679.13641, 1.27)
    assert stop == 680.40 and (stop - 679.13641) <= 1.27
    t = bot.size_trade("buy", 600.0, adr=8.0, equity=20_000)         # 0.25% of 20k = $50; cap = equity
    assert t["risk_dollars"] <= 50 and t["qty"] * 600 <= 20_000
