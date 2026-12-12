@echo off
REM Same test with double costs (0.38%% per side). The strategy should still be profitable.
freqtrade backtesting --config user_data/config.json --userdir user_data --timerange 20240101- --timeframe-detail 15m --fee 0.0038 --export trades
