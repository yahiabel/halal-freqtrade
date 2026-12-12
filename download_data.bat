@echo off
REM Download Binance candles (15m for fill simulation, 4h strategy, 1d regime). Re-run to update.
freqtrade download-data --config user_data/config.json --userdir user_data --timeframes 15m 4h 1d --timerange 20210101-
