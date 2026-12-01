from unittest.mock import Mock

import pandas as pd
import pytest

from its.strategies.core.optimization import EqualWeighted
from its.strategies.testing.backtest.core import load_registered_trading_strategy
from its.strategies.testing.backtest.vectorbt_backtest import (
    backtest_strategies_vectorbt,
)
from its.strategies_model.model import (
    ModelTRNFPMonthlyHigh1DayWithEQStopLoss1TakeProfit3Builder,
    ModelTRNFPMonthlyHigh1DayWithEQTrailingStop10Builder,
)

FIXED = ModelTRNFPMonthlyHigh1DayWithEQStopLoss1TakeProfit3Builder
TRAILING = ModelTRNFPMonthlyHigh1DayWithEQTrailingStop10Builder


@pytest.mark.parametrize(
    "builder, policy_name",
    [(FIXED, "fixed_stop_take_profit"), (TRAILING, "donchian_trailing_stop")],
)
def test_registered_trnfp_wrappers_use_the_hourly_monthly_core(builder, policy_name):
    versions = {"2024-03": "50"}
    registered = load_registered_trading_strategy(builder.__name__)
    strategy = registered(
        pd.DataFrame(), _runtime_context={"monthly_model_versions": versions}
    ).build()

    assert strategy.core.name == "TRNFP_monthly_high_1d_with_EQ"
    assert strategy.exit_policy.name == policy_name
    assert strategy.position_lifecycle.mode == "hold_until_exit"
    assert strategy.position_lifecycle.allocation_pct == 1.0
    assert strategy.supports_live_execution is False
    assert registered.BACKTEST_DEFAULTS["interval"] == "CANDLE_INTERVAL_HOUR"
    assert registered.BACKTEST_DEFAULTS["rebalance_freq"] == 1
    assert registered.BACKTEST_TICKERS == ("TRNFP",)
    signal = strategy.core.pipeline.named_steps["monthly_high_signal"]
    assert signal.horizon_days == 1
    assert signal.min_net_return_pct == 0.05
    assert signal.model_versions == versions
    assert isinstance(strategy.core.pipeline.named_steps["allocation"], EqualWeighted)


@pytest.mark.parametrize(
    "builder, exit_low, exit_open, reason, threshold, execution_price",
    [
        (FIXED, 98.0, 100.0, "stop_loss", 99.0, 99.0),
        (FIXED, 99.5, 100.0, "take_profit", 103.0, 103.0),
        (TRAILING, 98.0, 98.25, "trailing_stop", 98.5, 98.25),
    ],
)
def test_hourly_trnfp_exit_checks_each_candle_and_uses_original_entry(
    monkeypatch, builder, exit_low, exit_open, reason, threshold, execution_price
):
    dates = pd.date_range(end="2024-03-04 16:00", periods=247, freq="h", tz="UTC")
    session = dates[-7:]
    candles = pd.DataFrame(
        {
            "time": dates,
            "ticker": "TRNFP",
            "open": 100.0,
            "high": 100.5,
            "low": 99.5,
            "close": 100.0,
            "volume": 1_000.0,
            "candle_interval": "CANDLE_INTERVAL_HOUR",
            "is_complete": True,
        }
    )
    # Entries fill at close. The entry candle's earlier low cannot stop them out.
    candles.loc[candles.time.eq(session[1]), "low"] = 98.5
    candles.loc[candles.time.eq(session[2]), ["close", "high"]] = [101.0, 101.5]
    candles.loc[candles.time.eq(session[3]), ["low", "open", "high"]] = [
        exit_low,
        exit_open,
        104.0,
    ]

    loader = Mock()
    loader.name = "its-trnfp-hourly-price-windows-monthly"
    approved = {session[1], session[3], session[5]}

    def forecast(features, *, as_of):
        assert as_of.month == 3
        return [[-1, 2 if as_of in approved else 0, -1, 2, -1, 2]]

    loader.predict.side_effect = forecast
    loader.resolve_version.return_value = "50"
    monkeypatch.setattr(
        "its.strategies.core.signals.monthly_high_window_signal.MonthlyModelLoader",
        Mock(return_value=loader),
    )

    prices = candles.set_index("time")
    strategy = builder(candles).build()
    result = backtest_strategies_vectorbt(
        strategies=strategy,
        prices=prices[["close"]].rename(columns={"close": "TRNFP"}),
        open=prices[["open"]].rename(columns={"open": "TRNFP"}),
        high=prices[["high"]].rename(columns={"high": "TRNFP"}),
        low=prices[["low"]].rename(columns={"low": "TRNFP"}),
        trading_start_date=session[0],
        rebalance_freq=1,
        fees=0.0005,
        freq="1h",
    )[strategy.name]

    # Reject while flat, enter, hold on rejection, exit despite approval,
    # stay in cash on rejection, then enter again on a fresh approval.
    assert result.weights.TRNFP.tolist() == [0, 1, 1, 0, 0, 1, 1]
    assert len(result.execution_events) == 1
    event = result.execution_events.iloc[0]
    assert event["time"] == session[3]
    assert event["entry_time"] == session[1]
    assert event["entry_price"] == 100.0
    assert event["reason"] == reason
    assert event["threshold_price"] == pytest.approx(threshold)
    assert event["execution_price"] == pytest.approx(execution_price)
    assert result.portfolio.orders.records_readable["Side"].tolist() == [
        "Buy",
        "Sell",
        "Buy",
    ]
