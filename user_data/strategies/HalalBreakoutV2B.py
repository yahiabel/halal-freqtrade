"""Halal swing breakout - version 2, variant B, ported to Freqtrade.

Same rules and the same frozen settings as config_paper.yaml in halal-crypto-backtest
(Dec 2026 paper test). Spot only, long only, no leverage, cash in USDT.

Entry (checked when a 4-hour candle closes):
  - Daily regime: daily close above a rising 50-day EMA (rising = above its value 5 days ago).
    Coins other than BTC also need BTC's daily regime to be up.
  - 4-hour setup: EMA20 above EMA50 and ADX(14) above 20.
  - Trigger: the FIRST 4-hour close above the highest high of the previous 20 candles.
  - Volume: that candle's volume above the median of the previous 20 candles.
  - Buy limit at signal close + 0.05%, valid 30 minutes.

Exits:
  - Initial stop: signal close - 2.0 x ATR(14, 4h). Placed on Binance as a stop-loss-limit.
  - Once the highest high since entry reaches +1R, a trailing stop starts:
    highest high - 4.0 x ATR(4h), updated at each 4-hour close, never moved down.
  - Time stop: after 3 days (18 candles) exit if the trade never reached +0.5R.
  - Max hold: 30 days.
  - Regime flip: exit when the daily regime (or BTC's, for other coins) turns off.

Risk:
  - Position size: risk 0.5% of equity between entry and stop, capped at 25% of equity.
  - At most 3 open trades; at most 2 altcoins unless BTC is one of the open trades.
  - 12-hour cool-down on a coin after a stop-out that happened before trailing started.
  - No new entries after a 1.5% loss on the day or a 4% loss on the week (UTC).

Differences from the original engine are listed in the README.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

import numpy as np
import pandas as pd
from pandas import DataFrame

from freqtrade.persistence import Trade
from freqtrade.strategy import IStrategy, merge_informative_pair, stoploss_from_absolute

# ---------------------------------------------------------------- frozen settings (config_paper.yaml)
REGIME_EMA = 50
REGIME_SLOPE_DAYS = 5
SETUP_EMA_FAST = 20
SETUP_EMA_SLOW = 50
ADX_PERIOD = 14
ADX_MIN = 20
VOLUME_MEDIAN_BARS = 20
DONCHIAN_BARS = 20
BREAKOUT_STOP_ATR = 2.0
BREAKOUT_MAX_STOP_ATR = 3.5
ATR_PERIOD = 14
LIMIT_OFFSET = 0.0005
TRAIL_START_R = 1.0
CHANDELIER_ATR = 4.0
TIME_STOP_BARS = 18          # 4-hour candles = 3 days
TIME_STOP_MIN_R = 0.5
MAX_HOLD_BARS = 180          # 4-hour candles = 30 days
COOLDOWN_BARS = 3            # 4-hour candles = 12 hours

RISK_PER_TRADE = 0.005
MAX_POSITION_PCT = 0.25
MAX_ALTS_WITHOUT_BTC = 2
DAILY_LOSS_LIMIT = 0.015
WEEKLY_LOSS_LIMIT = 0.04
MIN_ORDER_USDT = 10

BTC_PAIR = "BTC/USDT"
BAR = timedelta(hours=4)
ENTRY_WINDOW = timedelta(minutes=15)   # orders only at the signal close, like the original
STOP_EXIT_REASONS = {"stop_loss", "stoploss_on_exchange", "trailing_stop_loss"}


# ---------------------------------------------------------------- indicators (same formulas as cryptobt)

def ema(s: pd.Series, n: int) -> pd.Series:
    return s.ewm(span=n, adjust=False, min_periods=n).mean()


def _wilder(s: pd.Series, n: int) -> pd.Series:
    return s.ewm(alpha=1.0 / n, adjust=False, min_periods=n).mean()


def true_range(high: pd.Series, low: pd.Series, close: pd.Series) -> pd.Series:
    prev = close.shift(1)
    tr = pd.concat([high - low, (high - prev).abs(), (low - prev).abs()], axis=1).max(axis=1)
    return tr.where(prev.notna(), high - low)


def atr(high: pd.Series, low: pd.Series, close: pd.Series, n: int = 14) -> pd.Series:
    return _wilder(true_range(high, low, close), n)


def adx(high: pd.Series, low: pd.Series, close: pd.Series, n: int = 14) -> pd.Series:
    up = high.diff()
    down = -low.diff()
    plus_dm = pd.Series(np.where((up > down) & (up > 0), up, 0.0), index=high.index)
    minus_dm = pd.Series(np.where((down > up) & (down > 0), down, 0.0), index=high.index)
    atr_ = atr(high, low, close, n)
    plus_di = 100 * _wilder(plus_dm, n) / atr_
    minus_di = 100 * _wilder(minus_dm, n) / atr_
    denom = (plus_di + minus_di).replace(0, np.nan)
    dx = 100 * (plus_di - minus_di).abs() / denom
    return _wilder(dx, n)


def prior_median(s: pd.Series, n: int) -> pd.Series:
    return s.shift(1).rolling(n, min_periods=n).median()


def _as_bool(s: pd.Series) -> pd.Series:
    return s.astype("boolean").fillna(False).astype(bool)


def daily_regime(daily: DataFrame) -> DataFrame:
    """regime_ok on daily candles: close above a rising 50-day EMA."""
    e = ema(daily["close"], REGIME_EMA)
    prev = e.shift(REGIME_SLOPE_DAYS)
    ok = ((daily["close"] > e) & (e > prev)).where(e.notna() & prev.notna())
    return DataFrame({"date": daily["date"], "regime_ok": _as_bool(ok)})


def entry_features(df: DataFrame) -> DataFrame:
    """4-hour indicators, setup, breakout signal and stop level. Adds columns in place."""
    df["atr"] = atr(df["high"], df["low"], df["close"], ATR_PERIOD)
    ef = ema(df["close"], SETUP_EMA_FAST)
    es = ema(df["close"], SETUP_EMA_SLOW)
    ax = adx(df["high"], df["low"], df["close"], ADX_PERIOD)
    df["setup_ok"] = _as_bool(((ef > es) & (ax > ADX_MIN)).where(es.notna() & ax.notna()))
    df["vol_ok"] = df["volume"] > prior_median(df["volume"], VOLUME_MEDIAN_BARS)

    level = df["high"].shift(1).rolling(DONCHIAN_BARS, min_periods=DONCHIAN_BARS).max()
    above = df["close"] > level
    df["breakout"] = above & ~above.shift(1, fill_value=False)
    df["stop_level"] = df["close"] - BREAKOUT_STOP_ATR * df["atr"]
    df["stop_valid"] = (df["stop_level"] < df["close"]) & \
        ((df["close"] - df["stop_level"]) <= BREAKOUT_MAX_STOP_ATR * df["atr"])
    return df


class HalalBreakoutV2B(IStrategy):
    INTERFACE_VERSION = 3

    timeframe = "4h"
    can_short = False                 # halal: spot, long only
    process_only_new_candles = True
    startup_candle_count = 400        # 66 days: enough for the 50-day EMA + 5-day slope

    minimal_roi = {"0": 100.0}        # no ROI exits; trades end by stop, trail or rule
    stoploss = -0.30                  # safety net only; the real stop comes from custom_stoploss
    use_custom_stoploss = True
    trailing_stop = False
    use_exit_signal = True
    exit_profit_only = False
    ignore_roi_if_entry_signal = False

    order_types = {
        "entry": "limit",
        "exit": "market",
        "emergency_exit": "market",
        "force_entry": "limit",
        "force_exit": "market",
        "stoploss": "limit",              # Binance spot: stop-loss-limit
        "stoploss_on_exchange": True,     # the stop sits on Binance even if the bot is offline
        "stoploss_on_exchange_interval": 60,
        "stoploss_on_exchange_limit_ratio": 0.99,
    }
    order_time_in_force = {"entry": "GTC", "exit": "GTC"}

    # ------------------------------------------------------------ data
    def informative_pairs(self):
        pairs = self.dp.current_whitelist() if self.dp else []
        inf = [(p, "1d") for p in pairs]
        if (BTC_PAIR, "1d") not in inf:
            inf.append((BTC_PAIR, "1d"))
        return inf

    def populate_indicators(self, dataframe: DataFrame, metadata: dict) -> DataFrame:
        pair = metadata["pair"]
        dataframe = entry_features(dataframe)

        own = daily_regime(self.dp.get_pair_dataframe(pair=pair, timeframe="1d"))
        dataframe = merge_informative_pair(dataframe, own, self.timeframe, "1d", ffill=True)
        regime = _as_bool(dataframe["regime_ok_1d"])
        if pair != BTC_PAIR:
            btc = daily_regime(self.dp.get_pair_dataframe(pair=BTC_PAIR, timeframe="1d"))
            btc = btc.rename(columns={"regime_ok": "btc_regime_ok"})
            dataframe = merge_informative_pair(dataframe, btc, self.timeframe, "1d", ffill=True)
            regime &= _as_bool(dataframe["btc_regime_ok_1d"])
        dataframe["regime_ok"] = regime
        return dataframe

    def populate_entry_trend(self, dataframe: DataFrame, metadata: dict) -> DataFrame:
        dataframe["enter_long"] = (
            dataframe["breakout"] & dataframe["stop_valid"] & dataframe["regime_ok"]
            & dataframe["setup_ok"] & dataframe["vol_ok"]
        ).astype(int)
        dataframe.loc[dataframe["enter_long"] == 1, "enter_tag"] = "breakout20"
        return dataframe

    def populate_exit_trend(self, dataframe: DataFrame, metadata: dict) -> DataFrame:
        dataframe["exit_long"] = 0     # exits come from custom_stoploss / custom_exit
        return dataframe

    # ------------------------------------------------------------ helpers
    def _df(self, pair: str) -> DataFrame:
        df, _ = self.dp.get_analyzed_dataframe(pair, self.timeframe)
        return df

    def _signal_row(self, df: DataFrame, entry_time: datetime):
        """The 4-hour candle whose close produced the entry (last one closed by entry_time)."""
        closed = df[df["date"] + BAR <= entry_time]
        return closed.iloc[-1] if len(closed) else None

    def _trade_state(self, trade: Trade, df: DataFrame) -> dict | None:
        """Initial stop, R, highest high of closed candles since entry, latest ATR, trailing flag."""
        init_stop = trade.get_custom_data("init_stop")
        if init_stop is None:
            row = self._signal_row(df, trade.open_date_utc)
            if row is None or not np.isfinite(row["stop_level"]):
                return None
            init_stop = float(row["stop_level"])
            trade.set_custom_data("init_stop", init_stop)
        rpu = trade.open_rate - init_stop
        if rpu <= 0:
            return None
        entry_candle = pd.Timestamp(trade.open_date_utc).floor("4h")
        since = df[df["date"] >= entry_candle]
        highest = float(since["high"].max()) if len(since) else trade.open_rate
        last = df.iloc[-1] if len(df) else None
        trailing = bool(trade.get_custom_data("trailing", False))
        if not trailing and highest >= trade.open_rate + TRAIL_START_R * rpu:
            trailing = True
            trade.set_custom_data("trailing", True)
        return {"init_stop": init_stop, "rpu": rpu, "highest": highest, "trailing": trailing,
                "atr": float(last["atr"]) if last is not None else np.nan,
                "regime_ok": bool(last["regime_ok"]) if last is not None else True}

    # ------------------------------------------------------------ entries
    def custom_entry_price(self, pair: str, trade: Trade | None, current_time: datetime,
                           proposed_rate: float, entry_tag: str | None, side: str, **kwargs) -> float:
        df = self._df(pair)
        limit = float(df.iloc[-1]["close"]) * (1 + LIMIT_OFFSET)
        # fills at the market price if that is at or below the limit (like the original engine)
        return min(proposed_rate, limit)

    def custom_stake_amount(self, pair: str, current_time: datetime, current_rate: float,
                            proposed_stake: float, min_stake: float | None, max_stake: float,
                            leverage: float, entry_tag: str | None, side: str, **kwargs) -> float:
        df = self._df(pair)
        last = df.iloc[-1]
        limit = float(last["close"]) * (1 + LIMIT_OFFSET)
        stop = float(last["stop_level"])
        if not (stop < limit):
            return 0
        equity = self._equity(Trade.get_open_trades())
        stake_risk = equity * RISK_PER_TRADE / (limit - stop) * limit
        stake_cap = equity * MAX_POSITION_PCT
        stake = min(stake_risk, stake_cap, max_stake)
        if stake < MIN_ORDER_USDT or (min_stake is not None and stake < min_stake):
            return 0
        return stake

    def confirm_trade_entry(self, pair: str, order_type: str, amount: float, rate: float,
                            time_in_force: str, current_time: datetime, entry_tag: str | None,
                            side: str, **kwargs) -> bool:
        # the order goes in at the signal close only. Without this, Freqtrade keeps retrying a
        # blocked signal for the whole 4-hour candle and enters late when a slot frees up.
        signal_close = self._df(pair).iloc[-1]["date"] + BAR
        if current_time - signal_close >= ENTRY_WINDOW:
            return False

        open_trades = Trade.get_open_trades()
        held = [t.pair for t in open_trades]

        # at most 2 altcoins unless BTC is held
        if pair != BTC_PAIR and BTC_PAIR not in held and \
                sum(1 for p in held if p != BTC_PAIR) >= MAX_ALTS_WITHOUT_BTC:
            return False

        # 12-hour cool-down after a stop-out that happened before trailing started
        closed = [t for t in Trade.get_trades_proxy(pair=pair, is_open=False) if t.close_date_utc]
        if closed:
            last = max(closed, key=lambda t: t.close_date_utc)
            if last.exit_reason in STOP_EXIT_REASONS and not last.get_custom_data("trailing", False) \
                    and current_time - last.close_date_utc < COOLDOWN_BARS * BAR:
                return False

        # daily / weekly loss limits (UTC day, ISO week)
        return not self._loss_limit_blocked(current_time, open_trades)

    # ------------------------------------------------------------ loss limits
    def _price(self, pair: str, at: datetime | None = None) -> float | None:
        """Close of the last 4-hour candle (closed by `at`, if given)."""
        df = self._df(pair)
        if at is not None:
            df = df[df["date"] + BAR <= at]
        return float(df.iloc[-1]["close"]) if len(df) else None

    def _profit_at(self, trade: Trade, price: float | None) -> float:
        return trade.calc_profit(price) if price and trade.amount else 0.0

    def _equity(self, open_trades) -> float:
        """Account value with open trades marked at the last 4-hour close."""
        return self.wallets.get_total_stake_amount() + sum(
            self._profit_at(t, self._price(t.pair)) for t in open_trades)

    def _pnl_since(self, start: datetime, open_trades, closed) -> float:
        """Change in account value since `start`, marking trades open at `start` from that price."""
        pnl = 0.0
        for t in closed:
            if t.close_date_utc is None or t.close_date_utc < start:
                continue
            pnl += t.close_profit_abs or 0.0
            if t.open_date_utc < start:
                pnl -= self._profit_at(t, self._price(t.pair, start))
        for t in open_trades:
            pnl += self._profit_at(t, self._price(t.pair))
            if t.open_date_utc < start:
                pnl -= self._profit_at(t, self._price(t.pair, start))
        return pnl

    def _loss_limit_blocked(self, current_time: datetime, open_trades=None) -> bool:
        """Like the original: once the day (week) is down 1.5% (4%) from its start, no new
        entries for the rest of that UTC day (ISO week), even if the account recovers."""
        now = current_time.astimezone(timezone.utc)
        day_start = now.replace(hour=0, minute=0, second=0, microsecond=0)
        week_start = day_start - timedelta(days=now.weekday())
        blocked = getattr(self, "_blocked", {})
        self._blocked = blocked
        if blocked.get("day") == day_start or blocked.get("week") == week_start:
            return True
        if open_trades is None:
            open_trades = Trade.get_open_trades()
        closed = [t for t in Trade.get_trades_proxy(is_open=False)
                  if t.close_date_utc and t.close_date_utc >= week_start]
        if not open_trades and not closed:
            return False
        equity = self._equity(open_trades)
        for key, start, limit in (("day", day_start, DAILY_LOSS_LIMIT),
                                  ("week", week_start, WEEKLY_LOSS_LIMIT)):
            pnl = self._pnl_since(start, open_trades, closed)
            ref = equity - pnl
            if ref > 0 and pnl <= -limit * ref:
                blocked[key] = start
        return blocked.get("day") == day_start or blocked.get("week") == week_start

    # ------------------------------------------------------------ exits
    def custom_stoploss(self, pair: str, trade: Trade, current_time: datetime, current_rate: float,
                        current_profit: float, after_fill: bool, **kwargs) -> float | None:
        state = self._trade_state(trade, self._df(pair))
        if state is None:
            return None
        stop = state["init_stop"]
        if state["trailing"] and np.isfinite(state["atr"]):
            stop = max(stop, state["highest"] - CHANDELIER_ATR * state["atr"])
        return stoploss_from_absolute(stop, current_rate, is_short=False, leverage=trade.leverage)

    def custom_exit(self, pair: str, trade: Trade, current_time: datetime, current_rate: float,
                    current_profit: float, **kwargs) -> str | None:
        df = self._df(pair)
        # check the loss limits at every 4-hour close while trades are open
        if len(df) and getattr(self, "_last_limit_check", None) != df.iloc[-1]["date"]:
            self._last_limit_check = df.iloc[-1]["date"]
            self._loss_limit_blocked(current_time)
        state = self._trade_state(trade, df)
        if state is None:
            return None
        held = current_time - trade.open_date_utc
        if held >= MAX_HOLD_BARS * BAR - timedelta(minutes=15):
            return "max_hold"
        if not state["trailing"] and held >= TIME_STOP_BARS * BAR - timedelta(minutes=15) and \
                state["highest"] < trade.open_rate + TIME_STOP_MIN_R * state["rpu"]:
            return "time_stop"
        if not state["regime_ok"]:
            return "regime_flip"
        return None
