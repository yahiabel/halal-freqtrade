# Halal breakout v2B on Freqtrade

Version 2, variant B of the halal swing strategy (4-hour breakout, holds days to weeks), ported
from `halal-crypto-backtest` to [Freqtrade](https://www.freqtrade.io) with the **same frozen
settings as the paper test** (`config_paper.yaml`, Dec 2026). Spot only, long only, no leverage,
cash in USDT, 10 coins: BTC, ETH, SOL, TRX, BCH, XLM, NEAR, ATOM, ETC, HBAR.

This project runs **alongside** the 6-month paper test, which stays the reference. It does
not change it. Its purpose:

1. Backtest the same rules in a second, independent engine.
2. Paper trade them on live prices in Freqtrade's dry-run mode.
3. Later, if both agree, trade live with the stop-loss placed on Binance itself.

Nothing here can place a real order unless you add API keys **and** set `"dry_run": false`.

## Files

| File | What it is |
|---|---|
| `user_data/strategies/HalalBreakoutV2B.py` | The strategy: rules, settings and risk limits |
| `user_data/config.json` | Bot settings: 10 coins, 10,000 USDT dry-run wallet, max 3 trades |
| `tests/test_strategy.py` | Checks: no look-ahead, settings frozen, signals identical to the original |
| `*.bat` | One-click commands for Windows |

## Setup in PyCharm (once)

Freqtrade 2026.11 needs **Python 3.12 or newer**.

1. Clone the repo in PyCharm: **File > New > Project from Version Control**, paste the repo URL.
2. **Settings > Project > Python Interpreter > Add Interpreter > Virtualenv**, base interpreter
   Python 3.12+.
3. In the **Terminal** tab:

   ```
   pip install -r requirements.txt
   python -m pytest -q
   ```

   Three tests should pass (the third is skipped unless the original project is found; see below).

If `pip install` fails on Windows, use Docker instead: install Docker Desktop and run each
command as `docker run --rm -v "%cd%/user_data:/freqtrade/user_data" freqtradeorg/freqtrade:2026.11 <command>`.

## Running it

| Step | Command (or double-click) | Time |
|---|---|---|
| 1. Download Binance candles, 2021 to today | `download_data.bat` | a few minutes first time |
| 2. Backtest 2024 to today (out-of-sample period) | `backtest.bat` | 1-3 minutes |
| 3. Same with double costs | `backtest_stress.bat` | 1-3 minutes |
| 4. Paper trade on live prices | `dry_run.bat` | runs until you close it |

Re-run step 1 before each backtest to add the newest days.

**Comparing with the original.** Freqtrade's backtest should land close to the original
out-of-sample result (expectancy +0.458R, profit factor 1.68, max drawdown 12.1%,
about 50 trades a year, 35% win rate). Not identical (see the differences below), but if trade
count, win rate or drawdown are far off, something is wrong and needs checking before step 4.

**Dry run vs your paper test.** Your paper test replays the day once a day. Freqtrade's dry run
is a bot that must keep running: if the PC sleeps, it misses entries (the stop is still
simulated when it comes back, at whatever the price is then). Expect small differences from
the paper test; the paper test is the one that decides GO / NO-GO.

## Checking it matches the original

`tests/test_strategy.py` compares every entry signal and stop level with the original engine
on synthetic data. Put this folder next to `halal-crypto-backtest` (or set `HALAL_BT_PATH`
to its path) and run `python -m pytest -q`; all 3 tests should pass.

When this port was built (12 Dec 2026), a full backtest of both engines on the same synthetic
data, 2024-01-01 to 2026-11-28, gave:

- Entry signals: 685 in both, all 685 identical, stop levels identical.
- Trades: all 86 trades of the original engine also taken by Freqtrade, at the same candle,
  each exiting within the same 4-hour window. Freqtrade had 3 more, opened on the last
  candle of the test, which the original skips by design.
- Profit: +1,087 USDT original vs +1,058 USDT Freqtrade.

Synthetic data only proves the two engines do the same thing; it says nothing about whether
the strategy makes money.

## Differences from the original engine

**Fixed 12 Dec 2026** after comparing both engines trade by trade on real Binance data (2024 to
Dec 2026): (1) Freqtrade retried a blocked signal for the whole 4-hour candle and entered late
when a slot freed up (9 extra trades, -258 USDT, which also pushed out trades the original
took); entries now happen only at the signal close. (2) The daily/weekly loss limit counted the
whole loss of trades opened before the day started, so it blocked entries the original allowed;
it now marks equity from the day/week start like the original. Position size now also counts
open trades' unrealized profit.

| | Original (`cryptobt`) | Freqtrade port |
|---|---|---|
| Slippage | 0.05% majors / 0.10% others per fill | No slippage model; covered by a higher fee (0.19% per side, 0.38% stress) |
| Entry fill | Limit at close + 0.05%, valid 2 candles of 15 min | Same limit, 30-minute timeout, placed only at the signal close; backtests use 15-minute candles (`--timeframe-detail 15m`) |
| Trailing-stop exit at a gap | Fills at the open | Same in backtest; live, the stop-loss-limit order on Binance may not fill on a big gap (Freqtrade then sells at market) |
| Daily / weekly loss limit | Equity marked every 15 min; once hit, no entries for the rest of the day/week | Same rule, but equity marked at each 4-hour close (and at each entry), so a dip that recovers within 4 hours is missed |
| Position size | Uses marked-to-market equity | Same, with open trades marked at the last 4-hour close |
| Regime-flip exit | Checked every 15 min (regime only changes at the daily close) | Checked every 4 hours; same result |
| Stop on exchange | n/a (simulation) | Live: stop-loss-limit on Binance, moved up as the trail rises |

## Going live later (not now)

Only after the paper test passes its review (around 11 Jun 2027). Then:

1. Create a Binance API key with **spot trading only**: no withdrawals, no margin, no futures,
   restricted to your IP.
2. Create `user_data/config.private.json` (it is git-ignored, never commit it):

   ```json
   {"dry_run": false, "exchange": {"key": "YOUR_KEY", "secret": "YOUR_SECRET"}}
   ```

3. Start with a small wallet and run
   `freqtrade trade --config user_data/config.json --config user_data/config.private.json --userdir user_data`.

## Halal constraints built in

- `trading_mode: spot`, `can_short = False`: no margin, no futures, no short selling, no leverage.
- Cash held in USDT; no interest-bearing products are used.
- The coin list is fixed. Add a coin only after it passes the liquidity screen **and** your own
  halal check of its business purpose, and only after the paper test ends.
