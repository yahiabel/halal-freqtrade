@echo off
REM Out-of-sample backtest, 2024 to today. Fee 0.19%% per side = Binance 0.10%% fee + slippage allowance.
freqtrade backtesting --config user_data/config.json --userdir user_data --timerange 20240101- --timeframe-detail 15m --fee 0.0019 --export trades
