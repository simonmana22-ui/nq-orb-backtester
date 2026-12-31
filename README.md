# nq-orb-backtester

Opening range breakout tests for Nasdaq futures (NQ / MNQ), built to check whether the
strategy could pass a funded-account (prop firm) challenge before paying for one.

**Status: research only. The honest backtest does not show an edge yet. Don't trade it with real money.**

## The paper-trading bot

`bot.py` trades on an Alpaca **paper** account (fake money). Strategy, from `research.py`
(chosen on 2019-2022 QQQ data, then held up on 2023-2026 data it never saw):

1. Trend: long only if yesterday closed above its 20-day average, otherwise short only.
2. Opening range = the first 5-minute candle (9:30-9:35).
3. The first 5-minute close outside the range decides the day: in the trend's direction,
   enter at once; against it, no trade.
4. Stop 10% of the average daily range away. No target. Close at 15:45. One trade a day, $100 risk.

The edge depends on acting within minutes, so a Claude scheduled task starts `python bot.py --watch`
at 9:33 and it watches each candle until it trades or 11:30. It prints how late it started.
Set `BOT_SYMBOL` to trade something other than QQQ.

```bash
python bot.py --dry-run          # one check, no orders
python -m pytest -q              # decision logic, 10 checks
python research.py qqq_5m.csv    # the 8-year study (download data with fetch_alpaca.py)
```

## The buy-the-dip bot

`dip_bot.py` trades SPY, IWM and DIA on the same Alpaca **paper** account (QQQ is left to `bot.py`).
Strategy, from `research_mr.py` (chosen on 2016-2020, held up on 2021-2026):

1. Only when the fund closed above its 200-day average (uptrend).
2. Buy after a sharp dip: 2-day RSI below 15 at the close.
3. Sell when 2-day RSI closes above 70, or after 10 trading days.
4. Decisions use the close; orders are market-on-open for the next morning. $20,000 per fund.

A Claude scheduled task runs `python dip_bot.py` at 19:07 New York time on weekdays (Alpaca accepts
market-on-open orders from 19:00 to 09:28). Its trades match `research_mr.py` on all 458 trades from 2016-2026.

```bash
python dip_bot.py --dry-run      # decide, place nothing
python research_mr.py data/      # the study (daily CSVs named spy_1d.csv etc.)
```

## Files

| File | What it is |
|---|---|
| `backtest.py` | Python backtester: realistic entries, costs, time-of-day results, prop challenge replay |
| `nq_orb.pine` | The same strategy as a TradingView script (paste into Pine Editor, add to an MNQ1! 5-minute chart) |
| `notebook.ipynb` | The original Colab notebook from August 2026 |

## The rules

1. Opening range = high and low of the first 15 minutes after 9:30 New York time.
2. Signal = the first 5-minute candle that closes above or below the range, before noon.
3. Enter at the next candle's open. Stop at the middle of the range; target 1x the risk.
4. One trade a day. Close anything still open at 3:55 PM.
5. Size: as many micro contracts as fit under the max risk; skip the day if not even one fits.

## Running it

```bash
pip install -r requirements.txt
python backtest.py --refresh          # download the latest 60 days, then test
python backtest.py --grid             # compare range lengths, stops and targets on two halves of the data
python backtest.py --max-risk 250 --range-minutes 30 --rr 2
```

### Using a TradingView export

On tradingview.com, open an `MNQ1!` (or `NQ1!`) 5-minute chart, export the chart data
(time format can be either option), then:

```bash
python backtest.py --csv MNQ1_5m.csv
python backtest.py --csv MNQ1_5m.csv --grid
```

Price data is saved to `nq_5m.csv` and grows each time you use `--refresh`
(Yahoo only serves the last 60 days of 5-minute candles). CSV files are kept out of git.

## Results so far (Oct 9 – Dec 18, 2026)

- Default settings: 32 trades, 43.8% win rate, -$797.
- Breakouts from 9:45 to 10:00 lost the most; 10:00 to 10:30 did best (8 trades only).
- A 30-minute range with the stop in the middle made money in both halves of the data,
  but on only 20 trades. That is too few to trust. It needs more data.
