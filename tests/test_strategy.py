"""Checks for the Freqtrade port of variant B.

    python -m pytest -q

test_no_lookahead and test_frozen_settings need nothing else.
test_signals_match_original compares every entry signal and stop level with the original
engine; it runs only if the halal-crypto-backtest folder is found (set HALAL_BT_PATH to its
path, or keep it next to this project).
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "user_data" / "strategies"))

from freqtrade.strategy import merge_informative_pair  # noqa: E402

import HalalBreakoutV2B as S  # noqa: E402


def _random_15m(seed: int, days: int = 500, start_price: float = 100.0) -> pd.DataFrame:
    rng = np.random.default_rng(seed)
    idx = pd.date_range("2022-01-01", periods=days * 96, freq="15min", tz="UTC")
    drift = np.repeat(rng.choice([4e-5, -4e-5, 0.0], size=days // 20 + 1), 96 * 20)[: len(idx)]
    r = drift + rng.standard_t(4, len(idx)) * 0.003
    close = start_price * np.exp(np.cumsum(r))
    open_ = np.concatenate([[close[0]], close[:-1]])
    high = np.maximum(open_, close) * (1 + np.abs(rng.normal(0, 0.0015, len(idx))))
    low = np.minimum(open_, close) * (1 - np.abs(rng.normal(0, 0.0015, len(idx))))
    vol = np.exp(rng.normal(0, 0.4, len(idx))) * (1 + 30 * np.abs(r)) * 1e6 / close
    return pd.DataFrame({"open": open_, "high": high, "low": low, "close": close, "volume": vol}, index=idx)


def _resample(df15: pd.DataFrame, rule: str) -> pd.DataFrame:
    agg = {"open": "first", "high": "max", "low": "min", "close": "last", "volume": "sum"}
    r = df15.resample(rule, label="left", closed="left").agg(agg).dropna(subset=["close"])
    return r.reset_index(names="date")


def _signals(h4: pd.DataFrame, d1: pd.DataFrame, btc_d1: pd.DataFrame | None) -> pd.DataFrame:
    df = S.entry_features(h4.copy())
    df = merge_informative_pair(df, S.daily_regime(d1), "4h", "1d", ffill=True)
    reg = S._as_bool(df["regime_ok_1d"])
    if btc_d1 is not None:
        b = S.daily_regime(btc_d1).rename(columns={"regime_ok": "btc_regime_ok"})
        df = merge_informative_pair(df, b, "4h", "1d", ffill=True)
        reg &= S._as_bool(df["btc_regime_ok_1d"])
    df["regime_ok"] = reg
    df["signal"] = df["breakout"] & df["stop_valid"] & df["regime_ok"] & df["setup_ok"] & df["vol_ok"]
    return df


def test_frozen_settings():
    """The settings must stay the ones frozen for the paper test."""
    assert (S.DONCHIAN_BARS, S.BREAKOUT_STOP_ATR, S.CHANDELIER_ATR) == (20, 2.0, 4.0)
    assert (S.RISK_PER_TRADE, S.MAX_POSITION_PCT) == (0.005, 0.25)
    assert S.HalalBreakoutV2B.can_short is False
    assert S.HalalBreakoutV2B.timeframe == "4h"


def test_no_lookahead():
    """Cutting off the future must not change any past signal or stop."""
    btc15, alt15 = _random_15m(1, start_price=30000), _random_15m(2)
    full = _signals(_resample(alt15, "4h"), _resample(alt15, "1D"), _resample(btc15, "1D"))
    assert full["signal"].sum() > 0, "test data produced no signals"
    for cut in ("2022-09-15 13:00", "2023-01-20 05:45", "2023-03-02 20:00"):
        a15, b15 = alt15[alt15.index < cut], btc15[btc15.index < cut]
        part = _signals(_resample(a15, "4h"), _resample(a15, "1D"), _resample(b15, "1D"))
        # only candles that had fully closed before the cut
        done = part["date"] + pd.Timedelta("4h") <= pd.Timestamp(cut, tz="UTC")
        p = part[done].set_index("date")
        f = full.set_index("date").loc[p.index]
        assert (p["signal"] == f["signal"]).all()
        np.testing.assert_allclose(p["stop_level"].dropna(), f["stop_level"].loc[p["stop_level"].dropna().index])


def _original_path() -> Path | None:
    for c in (os.environ.get("HALAL_BT_PATH"), ROOT.parent / "halal-crypto-backtest"):
        if c and (Path(c) / "cryptobt" / "signals.py").exists():
            return Path(c)
    return None


@pytest.mark.skipif(_original_path() is None, reason="halal-crypto-backtest not found (set HALAL_BT_PATH)")
def test_signals_match_original():
    path = _original_path()
    sys.path.insert(0, str(path))
    from cryptobt.config import load_config
    from cryptobt.signals import build_all
    from cryptobt.synthetic import make_synthetic

    cfg = load_config(path / "config_paper.yaml")
    syms = ["BTCUSDT", "ETHUSDT", "SOLUSDT", "NEARUSDT"]
    data = make_synthetic(syms, start="2022-01-01", end="2023-12-31")
    feats = build_all(data, cfg["strategy"])
    btc_d1 = _resample(data["BTCUSDT"], "1D")
    total = 0
    for s in syms:
        d = data[s]
        ft = _signals(_resample(d, "4h"), _resample(d, "1D"), None if s == "BTCUSDT" else btc_d1)
        ft = ft.set_index("date")
        f = feats[s]
        orig = f.index[f["signal"]] + pd.Timedelta("15min") - pd.Timedelta("4h")
        assert set(orig) == set(ft.index[ft["signal"]]), s
        np.testing.assert_allclose(ft.loc[orig, "stop_level"].to_numpy(),
                                   f.loc[f["signal"], "stop"].to_numpy(), rtol=1e-9)
        total += len(orig)
    assert total > 20
