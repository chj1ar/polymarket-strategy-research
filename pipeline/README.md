# Polymarket research pipeline

This command-line project collects public Polymarket International weather data, builds a point-in-time panel, and compares forecasting and paper-trading rules. It supports LaGuardia, Chicago O’Hare, Miami, Seattle–Tacoma, and Atlanta. The examples use Python 3.9 or later. The optional PMXT import uses DuckDB.

## Reproduce the example

Run these commands from the extracted project folder.

```sh
python3 -m unittest -v
python3 pipeline.py backtest \
  --panel example/laguardia-panel.json --source trade \
  --start 2026-07-01 --end 2026-08-10 \
  --output example/recomputed-report.json
```

The bundled panel includes 99 known settlements from the original LaGuardia pilot, normalized pre-cutoff trade prices, GFS/NAM model output, and archived order-book samples. The example uses expanding training windows and checks actual settlement times for each decision. Its scores can differ from the earlier fixed training split.

Read `paired_score_days` before comparing log loss or Brier score. For execution comparisons, use `common_trade_days` and `common_trade_pnl`. A null P&L means zero simulated fills. The strategy summaries report missing quotes, separate per-strategy coverage, tied-up capital at entry, realized net P&L, return on dollars spent, and net P&L if each fill had cost one cent more per share. The stress test reprices the same trades. Intervals use a circular five-observed-date-block bootstrap, grouping stations on the same date, and require at least 20 eligible dates with at least one fill in the sample.

## Collect new data

`collect` uses the documented airport station, full temperature ranges, published market settlement, and archived 12 UTC GFS/NAM station forecasts. The weather signal uses the maximum of three-hourly values over the local target date. It assumes the forecast was available four hours after its model run. Exact market rules are preserved in the panel. The model trains separately by station and settlement source family.

Set `TARGET` to a **listed target date** and start a capture before the prior day’s local decision time. The following example takes public book snapshots around 6:50 p.m. New York time the day before `TARGET`. For a one-shot connectivity check, omit `--around-cutoff`. A timed capture groups stations in the same local time zone. Use a separate process for each time zone.

```sh
python3 pipeline.py capture --target "$TARGET" \
  --stations KLGA KMIA KATL --around-cutoff --cache cache
```

Each snapshot records when the response arrived, the displayed best bid and ask, available quantities, the minimum order size, and the published market fee parameters. It reads the public book endpoint and needs no API credentials. For continued capture, repeat the command for each listed date at the chosen cutoff.

Once outcomes have settled, build or update the same panel with the capture cache. Include a sufficient historical training period. The following placeholders are ISO dates.

```sh
python3 pipeline.py collect --stations KLGA KORD KMIA KSEA KATL \
  --start "$FIRST_DATE" --end "$LAST_DATE" --cache cache --output panel.json

python3 pipeline.py backtest --panel panel.json --source book \
  --start "$TEST_START" --end "$TEST_END" --output report.json
```

Use the same `--decision HH:MM` in collection and capture. Backtests use the last snapshot at or before the decision and the first snapshot at or after the configured delay. Both snapshots must be within the quote tolerance. Use `--trades` on collection and `--source trade` on backtesting if using historical prints for the probability baseline. Trade history supports forecast scoring. Execution uses order-book quotes.

## Replay historical order books

For older dates, download the necessary PMXT v2 hourly Parquet files from the archive and put them in a local directory. Then install DuckDB and import the requested dates.

```sh
python3 -m pip install duckdb

python3 pipeline.py import-pmxt --panel panel.json --archive archive-hours \
  --start 2026-07-01 --end 2026-07-31 \
  --taker-rate 0.05 --delay 30 --output panel-with-books.json
```

This example uses the historical July weather coefficient. Confirm the coefficient for your archive dates and split imports when the fee schedule changes. Both sample times need to fit in the same UTC hour. Replay starts from the first observed full book per token within that hour. The archive can have gaps. Inspect quote and signal coverage before interpreting results.

## Compare strategies

The baseline normalizes either two-sided book midpoints or recent trade prices across the event’s temperature ranges. The other strategies are calibrated weather alone, a fixed-weight market blend with constant weather uncertainty, and the same blend with uncertainty varying according to forecast disagreement. The default blend assigns 25% to weather. `backtest.py` contains the candidate probability models, scoring, and execution rules.

A simulated order buys up to one contract side per station-day, with quantity fixed before the test. The rule requires a five-point modeled edge after fees and enough size at the decision ask. The delayed quote must offer that full size at the limit or better. Positions settle with the actual market outcome. The simulation assumes displayed liquidity is accessible and excludes market impact, rebates and partial fills. It reports one-cent entry stress as a check on that fill assumption. Maintain separate test periods for strategy changes.

## Sources

- [Polymarket market data and order books](https://docs.polymarket.com/market-data/prices-order-books)
- [Polymarket Data API v2](https://docs.polymarket.com/api-reference/data-api/overview)
- [Polymarket fee formula and current coefficients](https://docs.polymarket.com/trading/fees)
- [Historical Polymarket fee schedule](https://help.polymarket.com/en/articles/13364478-trading-fees)
- [Iowa Environmental Mesonet forecast archive](https://mesonet.agron.iastate.edu/mos/)
- [PMXT v2 archive via Pendulum Flow](https://archive.pendulumflow.com/formats/v2). The example reduces PMXT’s CC BY 4.0 archive to reconstructed top-of-book snapshots.
