# Feature ingestion jobs

Jobs load source data through Data Hub, compute features, and publish them to
the shared Feast offline store. The Compose job runtime supplies the Data Hub
endpoint, read credential and storage path; scripts contain no passwords.

## Daily OHLC percentage changes

`load_daily_ohlc_changes.py` populates the Feast feature view
`t_invest_daily_ohlc_changes`, keyed by `figi` and `candle_interval`.

| Feature | Formula |
| --- | --- |
| `open_pct_change_1d` | `100 * (open / previous_open - 1)` |
| `high_pct_change_1d` | `100 * (high / previous_high - 1)` |
| `low_pct_change_1d` | `100 * (low / previous_low - 1)` |
| `close_pct_change_1d` | `100 * (close / previous_close - 1)` |

A value of `5.0` means a 5% increase; `-5.0` means a 5% decrease. Previous means
the preceding completed trading candle for the same FIGI, including across
weekends and holidays. Data is never forward filled. A zero predecessor price
or a missing/non-finite OHLC price fails the job rather than publishing invalid
features.

The job loads 30 extra calendar days before `--start` to find a predecessor.
Increase `--lookback-days` for long trading suspensions. A first observed candle
without a predecessor is skipped and reported in `rows_without_predecessor`.
An empty load or a range with no computable features fails without writes.

`--start` and `--end` are inclusive **candle dates in Europe/Moscow**.
`time` records the current candle start, `previous_time` the predecessor's start.
`event_timestamp` is the current candle's end (start plus one day), matching
the raw daily-price feature view. The OHLC group is available only then.

From the repository root, build and register the feature view:

```bash
docker compose --profile jobs build data-backend jupyter feature-jobs feast
docker compose up -d --no-deps data-backend jupyter
docker compose run --rm --no-deps feast-init
```

Load the same SBER history used in the modeling notebook:

```bash
docker compose --profile jobs run --rm feature-jobs \
  --tickers SBER --start 2024-01-01 --end 2024-12-31
```

Use `--figis BBG004730N88` instead of `--tickers SBER` when working with IDs;
both options accept multiple instruments. Repeating or overlapping runs upsert
rows by FIGI, interval and event timestamp, using atomic monthly Parquet writes.
If source prices are corrected, rerun the affected candle dates and the next
trading candle, whose percentage changes depend on those prices.

In Jupyter, discover and retrieve the features with the existing client:

```python
from its.data_hub import DataHub

hub = DataHub()
features = hub.load(
    "daily_ohlc_changes",
    source="feast",
    figis=["BBG004730N88"],
    start="2024-01-01",
    end="2025-01-01",
    features=[
        "open_pct_change_1d", "high_pct_change_1d",
        "low_pct_change_1d", "close_pct_change_1d",
    ],
)
```

Data Hub filters offline reads by **event time**, so the read end date includes
January 1 to include the December 31 candle after its completion. The SDK's
`train_test` helper uses event time for this group automatically. The job writes
offline features; Feast historical queries can read them immediately after
registration. If online serving is needed, materialize this view separately:

```bash
docker compose exec feast feast materialize --views t_invest_daily_ohlc_changes \
  2024-01-01T00:00:00 2025-01-02T00:00:00
```

For local execution outside Docker, configure `DATA_BACKEND_BASE_URL` and
`DATA_HUB_TOKEN` in the runtime, then run:

```bash
poetry run python -m jobs.load_daily_ohlc_changes \
  --tickers SBER --start 2024-01-01 --end 2024-12-31 \
  --output-dir /path/to/feature_repo/data
```

The output directory must be the same storage that Feast and Data Hub read.
`DATA_HUB_FEAST_DATA_DIR` or `TINVEST_FEAST_DATA_DIR` supplies the default path.
The job does not require the optional raw-price mirroring setting to be enabled.

## Train and register a model

Open `ohlc_next_day_return.ipynb` in Jupyter to train a Random Forest on this
feature group. The notebook predicts the following trading candle's percentage
return, purges labels crossing the chronological test boundary, reports model
and baseline errors, and registers `its-ohlc-next-day-return` in MLflow. The run
stores a feature snapshot and its hash, model parameters, and test predictions.
Its last cell reloads the explicit registry version and verifies inference.

## TRNFP hourly features and future price windows

`load_hourly_ohlcv_lags.py` loads TQBR hourly data in annual chunks, with an
additional 30 calendar days of context per chunk. It upserts both the raw hourly
price source and `t_invest_hourly_ohlcv_lags` into Feast.

```bash
docker compose --profile jobs build data-backend feature-jobs feast jupyter
docker compose run --rm --no-deps feast-init
docker compose up -d --no-deps data-backend
docker compose --profile jobs run --rm --no-deps --entrypoint python feature-jobs \
  -m jobs.load_hourly_ohlcv_lags --tickers TRNFP --class-code TQBR \
  --start 2020-01-01 --end 2026-11-13
```

The feature group has 37 model inputs:

- `open_pct_change_1d` through `open_pct_change_7d`, and the corresponding
  `high`, `low`, `close`, and `volume` fields: `100 * (current / reference - 1)`.
- `weekday`: Monday=1 through Sunday=7 in Europe/Moscow.
- `hour`: candle-start hour in Europe/Moscow, 0–23; 0 denotes midnight.

One day is **24 elapsed hours**. Each reference is the last completed candle
available at or before the `event_timestamp - N * 24h` cutoff. If markets were
closed at the exact cutoff, the earlier available candle is used. Seven days of
reference context are required. A zero reference volume has no defined
percentage change and remains null; the model imputes it using training-only
statistics. No future reference is selected.

Read these features through the existing client:

```python
features = hub.load(
    "hourly_ohlcv_lags", source="feast", figis="BBG00475KHX6",
    interval="CANDLE_INTERVAL_HOUR", start="2020-01-01", end="2026-11-13",
)
```

`trnfp_hourly_price_windows.ipynb` trains a multi-output Random Forest pipeline.
It predicts future minimum low and maximum high over 24, 48, and 72 elapsed
hours, expressed as percentage changes from the origin close and converted back
to RUB for display. These are estimated price extrema, not calibrated confidence
intervals. A target needs a fully observed window with at least one future
candle. No trading is assumed or filled in historical closed-market windows.

The notebook trains on 2020–2024, selects settings on 2025, refits on pre-2026
data, and tests on 2026. Each split purges labels crossing its boundary using the
full 72-hour target cutoff. Timestamps and raw absolute prices are excluded from
model inputs; only the requested percentage changes and calendar markers enter
the estimator. Test metrics include low/high MAE, RUB MAE, whole-window
containment, two baselines, and a secondary evaluation on origins spaced at
least 72 hours apart. Overlapping hourly test windows are reported separately.

The registered model `its-trnfp-hourly-price-windows` includes its fitted
imputer, six-output estimator, feature/output contract, coverage report, dataset
snapshot hash, evaluation predictions, and charts in the linked MLflow run.
The notebook also saves a latest 24/48/72-hour forecast CSV and chart.

For monthly retraining and strategy backtests that select the previous month's
model, see [MONTHLY_MODELS.md](MONTHLY_MODELS.md). The job is
`jobs.train_trnfp_monthly`; the strategy interface is `MonthlyModelLoader`.
