"""Show why the strategy is or isn't entering: each coin's status on the latest closed 4h candle.

    .\\download_data.bat      (refresh candles first)
    python status.py

Reads the candles in user_data/data/binance; does not touch the running bot.
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

import pandas as pd
from freqtrade.strategy import merge_informative_pair

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT / "user_data" / "strategies"))
import HalalBreakoutV2B as S  # noqa: E402

DATA = ROOT / "user_data" / "data" / "binance"


def load(pair: str, tf: str) -> pd.DataFrame:
    df = pd.read_feather(DATA / f"{pair.replace('/', '_')}-{tf}.feather")
    df["date"] = pd.to_datetime(df["date"], utc=True)
    # drop a candle that has not closed yet
    step = {"4h": pd.Timedelta(hours=4), "1d": pd.Timedelta(days=1)}[tf]
    return df[df["date"] + step <= pd.Timestamp.now(tz="UTC")].reset_index(drop=True)


def yn(v) -> str:
    return "yes" if bool(v) else "no"


def main() -> None:
    pairs = json.loads((ROOT / "user_data" / "config.json").read_text())["exchange"]["pair_whitelist"]
    btc = S.daily_regime(load(S.BTC_PAIR, "1d")).rename(columns={"regime_ok": "btc_regime_ok"})
    btc_ok = bool(btc["btc_regime_ok"].iloc[-1])
    rows = []
    for pair in pairs:
        df = S.entry_features(load(pair, "4h"))
        df = merge_informative_pair(df, S.daily_regime(load(pair, "1d")), "4h", "1d", ffill=True)
        own = S._as_bool(df["regime_ok_1d"])
        if pair != S.BTC_PAIR:
            df = merge_informative_pair(df, btc, "4h", "1d", ffill=True)
            df["regime_ok"] = own & S._as_bool(df["btc_regime_ok_1d"])
        else:
            df["regime_ok"] = own
        df["signal"] = df["breakout"] & df["stop_valid"] & df["regime_ok"] & df["setup_ok"] & df["vol_ok"]
        last = df.iloc[-1]
        sig = df.loc[df["signal"], "date"]
        rows.append({
            "coin": pair.split("/")[0],
            "own daily trend up": yn(last["regime_ok_1d"]),
            "4h setup": yn(last["setup_ok"]),
            "ready to enter": yn(last["regime_ok"] and last["setup_ok"]),
            "last signal": (sig.iloc[-1] + S.BAR).strftime("%Y-%m-%d %H:%M") if len(sig) else "-",
        })
    print(f"Latest closed 4h candle: {(df['date'].iloc[-1] + S.BAR):%Y-%m-%d %H:%M} UTC")
    print(f"BTC daily trend up (needed for every coin): {yn(btc_ok)}\n")
    print(pd.DataFrame(rows).to_string(index=False))
    print("\nAn entry needs 'ready to enter' = yes, then a close above the 20-candle high on high volume.")


if __name__ == "__main__":
    main()
