@echo off
REM Paper trading on live Binance prices. No API key needed, no real orders. Leave this window open.
freqtrade trade --config user_data/config.json --userdir user_data --db-url sqlite:///user_data/dryrun.sqlite
