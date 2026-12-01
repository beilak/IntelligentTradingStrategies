# Previous-calendar-month models for strategy tests

The registered series is `its-trnfp-hourly-price-windows-monthly`.
Each version is trained on **one calendar month only**, in Europe/Moscow, and
is selected for prediction origins in the following calendar month.

| Training observations | Prediction origins |
| --- | --- |
| January 2020 | February 2020 |
| February 2020 | March 2020 |
| April 2023 | May 2023 |
| October 2026 | November 2026 |

Training candles and feature availability must both fall within the training
month. Every training label must be known strictly before the next month
starts. For the three-day target this removes origins in the final 72 hours.
Feature lookbacks can use earlier causal history, while estimator training
observations and labels stay in the specified month. Imputation is fitted only
on that month's training rows. Random Forest settings are fixed across all
months, without tuning on later years.

The source history supports 82 complete training months from January 2020
through October 2026. November 2026 is incomplete as of November 13 and is not
trained for December. January 2020 has no preceding training version in this
series. March 2022 has only 14 usable observations and is flagged with
`low_sample_month=true`; the loader does not substitute data from other months.

## Run or resume monthly training

```bash
docker compose --profile jobs build model-jobs jupyter strategy-backend
docker compose --profile jobs run --rm --no-deps model-jobs \
  --first-month 2020-01 --output-dir /home/modeler/work/monthly_trnfp
```

`--as-of` optionally freezes the data-availability cutoff, for example
`--as-of 2026-11-13T21:00:00+03:00`; without it the job uses current Moscow time.
Only complete training months before this cutoff are published. The current
prediction month can have partial evaluation data; labels with incomplete
future windows are excluded. Evaluation origins near the end of a prediction
month may have targets extending into the following month. Those observations
are evaluated but are not admitted to that month's training set.

Each completed run publishes a version with these tags:

- `training_month`, `prediction_month`, `training_policy`;
- `training_start`, `available_from`, `valid_until`;
- minimum/maximum candle and feature timestamps, maximum target timestamp;
- a fingerprint of the training snapshot and fixed parameters;
- instrument metadata and the low-sample flag.

Each MLflow run contains its training snapshot, 37-input/six-output contract,
next-month predictions, model errors and a training-mean baseline. Completed
versions with the same training fingerprint are reused on rerun.

The job writes to the persistent Jupyter workspace:

```text
monthly_trnfp/monthly_manifest.json
monthly_trnfp/monthly_summary.csv
monthly_trnfp/monthly_predictions.csv
monthly_trnfp/aggregate_metrics.csv
```

The manifest is checkpointed after every month and has `complete=true` after
the full series finishes. Registry versions are created now for historical
replay: `available_from` describes the simulated training cutoff, not the
MLflow artifact's actual creation date. Historical source revisions remain a
limitation of replaying the current feature-store snapshot.

## Use in a strategy

Ready TRNFP-only 1-, 2-, and 3-day strategy builders with fee/tax entry gates
and EqualWeighted allocation are documented in
[TRNFP monthly ML strategies](../docs/strategies/trnfp_monthly_ml.md).

Construct a loader once for a strategy/backtest run, then pass the simulated
prediction-origin timestamp to it:

```python
from its.data_hub.hourly_modeling import hourly_model_inputs
from its.strategies.model_registry import MonthlyModelLoader

models = MonthlyModelLoader("its-trnfp-hourly-price-windows-monthly")

# In a simulation running in May 2023, this selects April 2023's fitted model.
predicted_percentages = models.predict(
    hourly_model_inputs(feature_rows),
    as_of="2023-05-15T12:00:00+03:00",
)
```

For a batch spanning different months, dispatch every row by its own timestamp:

```python
predicted_percentages = models.predict_for_dates(
    hourly_model_inputs(feature_rows),
    feature_rows["event_timestamp"],
)
```

The helper preserves input row order, caches models by explicit version, and
captures the registry catalog on first use. Raw timestamps stay outside model
inputs. Missing versions or metadata permitting future/cumulative training
raise an error; there is no fallback to the latest or a different month's model.
The six outputs remain low/high percentage changes for 24, 48 and 72 hours, in
that order. Convert each output to price using the corresponding origin close:
`origin_close * (1 + predicted_percentage / 100)`.

For repeatable backtests, pin the entire mapping from a completed manifest:

```python
import json
from pathlib import Path

manifest = json.loads(Path("monthly_trnfp/monthly_manifest.json").read_text())
assert manifest["complete"]
models = MonthlyModelLoader(manifest["model_name"], versions=manifest["versions"])
```

Use the new monthly series name. The earlier whole-history model remains
separate and does not satisfy this loading policy.
