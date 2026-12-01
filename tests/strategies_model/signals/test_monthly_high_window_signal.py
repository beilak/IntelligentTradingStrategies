from unittest.mock import Mock

import numpy as np
import pandas as pd
import pytest
from sklearn.base import clone

from its.data_hub.hourly_modeling import hourly_model_inputs
from its.data_hub.schema import HOURLY_OHLCV_FEATURES
from its.features.hourly_ohlcv_lags import HOUR, build_hourly_ohlcv_lags
from its.strategies.core.signals import MonthlyHighWindowSignal

MODULE = "its.strategies.core.signals.monthly_high_window_signal"


@pytest.fixture
def candles():
    dates = pd.date_range("2024-02-15", "2024-03-01", freq="h", tz="UTC")
    closes = 100 + np.arange(len(dates)) * 0.1
    return pd.DataFrame(
        {
            "time": dates,
            "ticker": "TRNFP",
            "figi": MonthlyHighWindowSignal.FIGI,
            "class_code": "TQBR",
            "candle_interval": "CANDLE_INTERVAL_HOUR",
            "is_complete": True,
            "open": closes - 0.01,
            "high": closes + 0.1,
            "low": closes - 0.1,
            "close": closes,
            "volume": 1_000 + np.arange(len(dates)),
        }
    )


@pytest.fixture
def returns(candles):
    return pd.DataFrame(
        {"OTHER": 0.0, "TRNFP": 0.01},
        index=pd.DatetimeIndex(candles.time.iloc[:-1]),
    )


@pytest.fixture
def loader_factory(monkeypatch):
    loader = Mock()
    loader.name = "its-trnfp-hourly-price-windows-monthly"
    loader.predict.return_value = [[-1, 1, -2, 2, -3, 3]]
    loader.resolve_version.return_value = "50"
    factory = Mock(return_value=loader)
    monkeypatch.setattr(f"{MODULE}.MonthlyModelLoader", factory)
    return factory


@pytest.mark.parametrize("horizon", [1, 2, 3])
def test_cost_formula_and_correct_forecast_head(
    candles, returns, loader_factory, horizon
):
    signal = MonthlyHighWindowSignal(candles, horizon_days=horizon).fit(returns)
    current = candles.close.iloc[-2]
    high = current * (1 + horizon / 100)
    gross = high - current
    expected_fees = 0.0005 * (current + high)
    expected_tax = 0.13 * gross
    assert signal.get_support().tolist() == [False, True]
    assert signal.transform(returns).columns.tolist() == ["TRNFP"]
    pd.testing.assert_index_equal(signal.transform(returns).index, returns.index)
    assert signal.diagnostics_.loc["TRNFP"].to_dict() == pytest.approx(
        {
            "current_price": current,
            "predicted_high": high,
            "gross_profit": gross,
            "fees": expected_fees,
            "tax": expected_tax,
            "net_profit": gross - expected_fees - expected_tax,
            "net_return_pct": 100 * (gross - expected_fees - expected_tax) / current,
        }
    )
    assert signal.diagnostics_.loc["OTHER"].isna().all()
    assert signal.model_version_ == "50"
    assert signal.feature_available_at_ == returns.index[-1] + HOUR


@pytest.mark.parametrize("high_pct", [-1, 0, 0.1, 1])
def test_cost_gate_and_nonnegative_tax(candles, returns, loader_factory, high_pct):
    loader_factory.return_value.predict.return_value = [[-2, high_pct, -2, 2, -3, 3]]
    signal = MonthlyHighWindowSignal(candles).fit(returns)
    assert signal.get_support().tolist() == [False, high_pct == 1]
    assert signal.diagnostics_.loc["TRNFP", "tax"] >= 0
    if high_pct <= 0:
        assert signal.diagnostics_.loc["TRNFP", "tax"] == 0


def test_break_even_is_not_a_buy(candles, returns, loader_factory):
    threshold_pct = 100 * (2 * 0.0005) / (1 - 0.13 - 0.0005)
    loader_factory.return_value.predict.return_value = [
        [-1, threshold_pct, -2, 2, -3, 3]
    ]
    signal = MonthlyHighWindowSignal(candles).fit(returns)
    assert not signal.get_support().any()
    assert signal.diagnostics_.loc["TRNFP", "net_profit"] == pytest.approx(0, abs=1e-12)


@pytest.mark.parametrize(
    "net_pct, buys", [(0.0499, False), (0.05, True), (0.0501, True)]
)
def test_net_return_gate(candles, returns, loader_factory, net_pct, buys):
    high_pct = (net_pct + 100 * 2 * 0.0005) / (1 - 0.13 - 0.0005)
    loader_factory.return_value.predict.return_value = [[-1, high_pct, -2, 2, -3, 3]]
    signal = MonthlyHighWindowSignal(candles).fit(returns)
    assert signal.diagnostics_.loc["TRNFP", "net_return_pct"] == pytest.approx(net_pct)
    assert signal.get_support().tolist() == [False, buys]


def test_rebalance_month_uses_moscow_execution_date_not_last_candle(
    candles, returns, loader_factory
):
    # UTC February 29, but already March in Moscow. The last candle is older.
    returns = returns.iloc[:-30].copy()
    returns.attrs["rebalance_timestamp"] = pd.Timestamp("2024-02-29T21:00Z")
    signal = MonthlyHighWindowSignal(candles).fit(returns)
    as_of = loader_factory.return_value.predict.call_args.kwargs["as_of"]
    assert as_of == pd.Timestamp("2024-03-01T00:00+03:00")
    assert signal.feature_available_at_ < as_of
    assert signal.feature_available_at_ == returns.index[-1] + HOUR


def test_explicit_origin_and_no_time_features(candles, returns, loader_factory):
    signal = MonthlyHighWindowSignal(candles, as_of="2024-03-01 10:00").fit(returns)
    expected = hourly_model_inputs(
        build_hourly_ohlcv_lags(candles.iloc[:-1]).iloc[[-1]]
    )
    pd.testing.assert_frame_equal(signal.features_, expected)
    assert signal.features_.columns.tolist() == list(HOURLY_OHLCV_FEATURES)
    assert "time" not in signal.features_ and "previous_time" not in signal.features_
    assert signal.prediction_as_of_.hour == 10


def test_future_and_incomplete_candles_cannot_change_decision(
    candles, returns, loader_factory
):
    baseline = MonthlyHighWindowSignal(candles).fit(returns)
    modified = candles.copy()
    # Huge execution/future prices must never reach inference inputs.
    modified.loc[
        modified.time > returns.index[-1], ["open", "high", "low", "close"]
    ] *= 100
    future = modified.iloc[[-1]].copy()
    future["time"] += pd.Timedelta(10, unit="D")
    incomplete = modified.iloc[[-2]].copy()
    incomplete["time"] += pd.Timedelta(30, unit="min")
    incomplete["is_complete"] = False
    candidate = MonthlyHighWindowSignal(
        pd.concat([modified, future, incomplete], ignore_index=True)
    ).fit(returns)
    pd.testing.assert_frame_equal(candidate.features_, baseline.features_)
    pd.testing.assert_frame_equal(candidate.diagnostics_, baseline.diagnostics_)
    np.testing.assert_array_equal(candidate.get_support(), baseline.get_support())


def test_closed_candle_not_available_before_hour_end(candles, returns, loader_factory):
    as_of = returns.index[-1] + pd.Timedelta(30, unit="min")
    signal = MonthlyHighWindowSignal(candles, as_of=as_of).fit(returns)
    assert signal.feature_available_at_ == returns.index[-1]
    assert signal.diagnostics_.loc["TRNFP", "current_price"] == candles.close.iloc[-3]


@pytest.mark.parametrize("empty_kind", ["short", "incomplete", "absent"])
def test_insufficient_history_stays_in_cash(
    candles, returns, loader_factory, empty_kind
):
    if empty_kind == "short":
        candles = candles.tail(20)
    elif empty_kind == "incomplete":
        candles["is_complete"] = False
    else:
        candles["ticker"] = "OTHER"
    signal = MonthlyHighWindowSignal(candles).fit(returns)
    assert not signal.get_support().any()
    assert signal.model_version_ is None
    loader_factory.assert_not_called()


def test_missing_trnfp_avoids_model_loading(returns, loader_factory):
    signal = MonthlyHighWindowSignal().fit(returns[["OTHER"]])
    assert signal.get_support().tolist() == [False]
    loader_factory.assert_not_called()


def test_loader_cache_and_pinning_survive_repeated_fits(
    candles, returns, loader_factory
):
    versions = {"2024-03": "50"}
    signal = MonthlyHighWindowSignal(candles, model_versions=versions)
    clone(signal)  # constructor remains sklearn-compatible
    signal.fit(returns.iloc[:-1]).fit(returns)
    loader_factory.assert_called_once_with(signal.model_name, versions=versions)
    assert loader_factory.return_value.predict.call_count == 2
    signal.set_params(model_versions={"2024-03": "150"}).fit(returns)
    assert loader_factory.call_count == 2


@pytest.mark.parametrize(
    "params, message",
    [
        ({"horizon_days": 0}, "horizon_days"),
        ({"horizon_days": True}, "horizon_days"),
        ({"horizon_days": 1.0}, "horizon_days"),
        ({"lookback_days": 7}, "lookback_days"),
        ({"lookback_days": 8.5}, "lookback_days"),
        ({"fee_rate": -1}, "fee_rate"),
        ({"fee_rate": np.inf}, "fee_rate"),
        ({"tax_rate": np.nan}, "tax_rate"),
        ({"tax_rate": 1}, "tax_rate"),
        ({"model_name": ""}, "model_name"),
    ],
)
def test_invalid_parameters(candles, returns, params, message):
    with pytest.raises(ValueError, match=message):
        MonthlyHighWindowSignal(candles, **params).fit(returns)


@pytest.mark.parametrize("column", ["time", "volume", "is_complete", "candle_interval"])
def test_missing_context_fails(candles, returns, column):
    with pytest.raises(ValueError, match="asset_universe_prices requires"):
        MonthlyHighWindowSignal(candles.drop(columns=column)).fit(returns)


@pytest.mark.parametrize(
    "column, value, message",
    [
        ("candle_interval", "CANDLE_INTERVAL_DAY", "Expected hourly"),
        ("figi", "wrong", "FIGI"),
        ("class_code", "TQTF", "TQBR"),
        ("time", pd.NaT, "timestamps"),
        ("volume", np.inf, "finite"),
    ],
)
def test_invalid_source_context(candles, returns, column, value, message):
    candles[column] = value
    with pytest.raises(ValueError, match=message):
        MonthlyHighWindowSignal(candles).fit(returns)


@pytest.mark.parametrize(
    "forecast",
    [
        [[1, 2]],
        [[0, np.nan, 0, 2, 0, 3]],
        [[2, 1, 0, 2, 0, 3]],
        [[-101, 1, 0, 2, 0, 3]],
    ],
)
def test_invalid_model_output_fails(candles, returns, loader_factory, forecast):
    loader_factory.return_value.predict.return_value = forecast
    with pytest.raises(ValueError, match="Monthly range model"):
        MonthlyHighWindowSignal(candles).fit(returns)


def test_missing_month_is_not_silently_replaced(candles, returns, loader_factory):
    loader_factory.return_value.predict.side_effect = LookupError("No model trained")
    with pytest.raises(LookupError, match="No model trained"):
        MonthlyHighWindowSignal(candles).fit(returns)


def test_lookback_is_bounded(candles, returns, loader_factory):
    signal = MonthlyHighWindowSignal(candles, lookback_days=8).fit(returns)
    assert signal.observations_used_ <= 8 * 24
    assert signal.get_support().tolist() == [False, True]
