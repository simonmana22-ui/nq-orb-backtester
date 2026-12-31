"""Checks for the buy-the-dip decision logic (no network). Run: python -m pytest -q"""
from datetime import date
import numpy as np
import pandas as pd
import dip_bot as B


def series(closes):
    idx = pd.bdate_range("2025-01-01", periods=len(closes))
    return pd.DataFrame({"close": closes}, index=idx)


UPTREND = list(np.linspace(100, 150, 230))


def test_buys_a_sharp_dip_in_an_uptrend():
    d = B.decide(series(UPTREND + [146, 142]), None)
    assert d["action"] == "buy" and d["rsi2"] < 15


def test_no_buy_without_a_dip():
    assert B.decide(series(UPTREND + [151]), None)["action"] == "none"


def test_no_buy_in_a_downtrend():
    down = list(np.linspace(150, 100, 230)) + [97, 95]
    d = B.decide(series(down), None)
    assert d["action"] == "none" and "uptrend" in d["why"]


def test_no_buy_without_200_days_of_history():
    assert B.decide(series(list(np.linspace(100, 120, 50)) + [115, 110]), None)["action"] == "none"


def test_sells_on_the_bounce():
    s = series(UPTREND + [146, 142, 147, 151])
    d = B.decide(s, entry_day=s.index[-3].date())
    assert d["action"] == "sell" and "bounced" in d["why"]


def test_holds_while_waiting():
    s = series(UPTREND + [146, 142, 141])
    assert B.decide(s, entry_day=s.index[-1].date())["action"] == "hold"


def test_sells_after_ten_trading_days():
    s = series(UPTREND + [146, 142] + [141 - 0.3 * i for i in range(11)])
    entry = s.index[-11].date()                     # bought 10 trading days ago
    d = B.decide(s, entry_day=entry)
    assert d["held"] == 10 and d["action"] == "sell" and "held 10" in d["why"]
