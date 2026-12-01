# TRNFP monthly ML strategies

Three registered strategy builders use the previously trained
`its-trnfp-hourly-price-windows-monthly` MLflow series:

| Builder in `its.strategies.models` | Predicted high horizon |
| --- | --- |
| `ModelTRNFPMonthlyHigh1DayWithEQBuilder` | 24 elapsed hours |
| `ModelTRNFPMonthlyHigh2DayWithEQBuilder` | 48 elapsed hours |
| `ModelTRNFPMonthlyHigh3DayWithEQBuilder` | 72 elapsed hours |

Each pipeline has an explicit `TickerSelector(["TRNFP"])`, a
`MonthlyHighWindowSignal`, and the existing `EqualWeighted` allocator.
Eligible TRNFP receives weight 1; every other asset receives zero. A rejected
signal or insufficient feature history produces an all-cash rebalance.

## Entry rule

Let `P` be the latest completed hourly close and `r` the model's predicted
high percentage change for the selected horizon. Per share:

```text
H = P * (1 + r / 100)
gross_profit = H - P
fees = 0.0005 * (P + H)
tax = 0.13 * max(gross_profit, 0)
net_profit = gross_profit - fees - tax
net_return_pct = 100 * net_profit / P
buy = net_return_pct >= 0.05
```

The 0.05% minimum is inclusive, with a small floating-point tolerance.
The signal exposes it as `min_net_return_pct` and records the predicted
percentage in `diagnostics_["net_return_pct"]`.
For example, `P=100`, `H=101` gives gross profit 1, fees 0.1005, tax 0.13,
and estimated net profit 0.7695. The tax expression is the requested signal
estimate; portfolio accounting does not deduct an additional 13% tax.

The engine re-evaluates this rule at each configured rebalance and sells to
cash when it fails. The forecast horizon does not impose a holding period or
place a take-profit order at `H`. A predicted high need not be reached.

## Causal data and model selection

Use **TQBR / TRNFP / CANDLE_INTERVAL_HOUR**. The signal rejects other candle
intervals. Supply long-form `time`, `ticker`, `candle_interval`, `is_complete`,
OHLC and `volume`; FIGI and class, when present, must match the instrument.
Naive candle timestamps follow the repository's UTC convention.

The signal uses the context already truncated by the backtest and additionally
requires completion and `candle_start + 1h <= inference_time`. It computes the
same 37 training inputs: OHLCV percentage changes over 1–7 elapsed days plus
Moscow weekday/hour markers. Raw timestamps, absolute prices, targets and
`previous_time` never enter the model. At most 30 calendar days of context are
processed per rebalance; inadequate lag history stays in cash.

The execution/rebalance date is passed separately in the returns DataFrame's
`attrs["rebalance_timestamp"]`. Model selection uses its **Moscow calendar
month**, including when the latest candle belongs to an earlier month. Thus
March 2024 inference loads February 2024 training (currently version 50).
Registry training/availability tags are validated; missing months or invalid
models raise errors. Versions are cached across rebalances and the catalog is
captured on first use. No global latest-version fallback is used.

For direct signal fitting, supply `as_of` explicitly when the execution time
differs from the last return candle's close time. An explicit naive `as_of`
means Moscow time. Use chronological rebalancing backtests for this strategy;
ordinary CPCV fits a static allocation per segment and does not refresh an
hourly forecast inside that segment.

## Run a backtest

In Strategy UI, select any of the three builders and open **Backtesting**.
The form defaults to **1 Hour** under **Rebalance freq** and a **0.05%**
portfolio transaction fee. Choose **Hour** directly in the rebalance
dropdown to set the candle interval to **Hour**. A frequency of **1 Hour**
rebalances on every available hourly candle. Set the data start date up to
30 days before the trading start to give the strategy warm-up history.

The monthly series currently supports prediction months February 2020 through
November 2026. See [monthly model training](../../jobs/MONTHLY_MODELS.md) for
data cutoff, model-quality and historical-snapshot limitations.

```python
import pandas as pd

from its.data_hub import DataHub
from its.strategies.models import ModelTRNFPMonthlyHigh1DayWithEQBuilder
from its.strategies.testing.backtest.core import build_close_prices
from its.strategies.testing.backtest.vectorbt_backtest import (
    backtest_strategies_vectorbt,
)

with DataHub() as hub:
    candles = hub.load(
        "prices", source="feast", figis="BBG00475KHX6",
        start="2024-02-01", end="2024-03-31",
        interval="CANDLE_INTERVAL_HOUR",
        features=["open", "high", "low", "close", "volume", "is_complete"],
    )
candles["ticker"] = "TRNFP"
strategy = ModelTRNFPMonthlyHigh1DayWithEQBuilder(candles).build()
result = backtest_strategies_vectorbt(
    strategies=strategy,
    prices=build_close_prices(candles),
    rebalance_freq=1,
    trading_start_date=pd.Timestamp("2024-03-01"),
    fees=0.0005,
    freq="h",
)[strategy.name]
```

To pin registry versions, construct a builder with
`_runtime_context={"monthly_model_versions": manifest["versions"]}` using the
monthly job's manifest. The fitted signal exposes `diagnostics_` (prices,
profit, fees, tax), `model_version_`, `prediction_as_of_`,
`feature_available_at_`, `features_`, and `observations_used_` for inspection.

## Trading Strategies with exits

Under **Trading Strategies** in Strategy UI, the two TRNFP wrappers use
`ModelTRNFPMonthlyHigh1DayWithEQBuilder` for entry. The same 0.05% minimum
predicted net return applies. The default is one rebalance per available hourly
TRNFP candle. Allow about 30 days of data before the trading start for signal
warm-up.

| Builder | Exit |
| --- | --- |
| `ModelTRNFPMonthlyHigh1DayWithEQStopLoss1TakeProfit3Builder` | 1% stop loss or 3% take profit from the original entry price |
| `ModelTRNFPMonthlyHigh1DayWithEQTrailingStop10Builder` | Stop at the lowest low of the last 10 completed candles, refreshed at rebalance and allowed to move only up |

Entry fills are modeled at the rebalance close. An approved entry targets
100% TRNFP. Subsequent bars check the open position's exit policy even when the
entry signal is false. An exit moves to cash, and a new entry requires an
approved signal on a later rebalance. Both wrappers are available for
backtesting.

With fixed stops, the simulator gives the stop loss precedence if both
thresholds are reached in one candle and assumes fills at the thresholds,
including price gaps. The trailing stop uses the candle's open when it gaps
below the active stop.
