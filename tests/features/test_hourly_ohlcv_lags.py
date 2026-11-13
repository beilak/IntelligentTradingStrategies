import numpy as np
import pandas as pd
import pytest

from its.data_hub.hourly_modeling import (
    RANGE_TARGETS,
    build_range_targets,
    hourly_model_inputs,
)
from its.data_hub.offline import read_offline
from its.data_hub.schema import HOURLY_OHLCV_FEATURES
from its.features.hourly_ohlcv_lags import (
    build_hourly_ohlcv_lags,
    save_hourly_ohlcv_lags,
)


def candles(n=300):
    prices = np.arange(n, dtype=float) + 100
    return pd.DataFrame(
        {
            "figi": "A",
            "time": pd.date_range("2024-01-01", periods=n, freq="h", tz="UTC"),
            "open": prices,
            "high": prices + 1,
            "low": prices - 1,
            "close": prices,
            "volume": prices * 10,
            "is_complete": True,
        }
    )


def test_lags_are_elapsed_days_and_markers_use_moscow_time():
    source = candles()
    features = build_hourly_ohlcv_lags(source)
    row = features.iloc[0]
    assert row.time == source.time.iloc[168]
    assert row.close_pct_change_1d == pytest.approx((268 / 244 - 1) * 100)
    assert row.close_pct_change_7d == pytest.approx((268 / 100 - 1) * 100)
    assert row.weekday == 1
    assert row.hour == 3
    assert row.event_timestamp == row.time + pd.Timedelta(1, unit="h")
    assert hourly_model_inputs(features).columns.tolist() == list(HOURLY_OHLCV_FEATURES)


def test_reference_is_always_at_or_before_cutoff_including_market_gaps():
    source = candles().drop(index=range(120, 145)).reset_index(drop=True)
    features = build_hourly_ohlcv_lags(source)
    row = features.iloc[0]
    assert row.time.hour == 0
    assert row.close_pct_change_1d == pytest.approx((268 / 219 - 1) * 100)


def test_future_prices_do_not_change_past_features():
    source = candles()
    before = build_hourly_ohlcv_lags(source)
    source.loc[299, ["open", "high", "low", "close"]] *= 10
    after = build_hourly_ohlcv_lags(source)
    pd.testing.assert_frame_equal(before.iloc[:-1], after.iloc[:-1])


def test_zero_volume_is_undefined_not_infinite():
    source = candles()
    source.loc[0, "volume"] = 0
    features = build_hourly_ohlcv_lags(source)
    assert pd.isna(features.iloc[0].volume_pct_change_7d)
    assert not np.isinf(hourly_model_inputs(features).to_numpy()).any()


def test_multifigi_and_partial_candles_are_separated():
    source = candles()
    partial = source.iloc[-1:].assign(is_complete=False, figi="C")
    features = build_hourly_ohlcv_lags(
        pd.concat([source, source.assign(figi="B"), partial])
    )
    assert set(features.figi) == {"A", "B"}
    a = features.loc[features.figi.eq("A"), list(HOURLY_OHLCV_FEATURES)].reset_index(
        drop=True
    )
    b = features.loc[features.figi.eq("B"), list(HOURLY_OHLCV_FEATURES)].reset_index(
        drop=True
    )
    pd.testing.assert_frame_equal(a, b)


def test_targets_use_future_extrema_and_complete_24_48_72_hour_windows():
    source = candles()
    source["event_timestamp"] = source.time + pd.Timedelta(1, unit="h")
    targets = build_range_targets(source)
    assert targets.iloc[0].target_low_1d == 0
    assert targets.iloc[0].target_high_1d == pytest.approx(25)
    assert targets.iloc[0].target_high_2d == pytest.approx(49)
    assert targets.iloc[0].target_high_3d == pytest.approx(73)
    assert targets.iloc[-72:]["target_high_3d"].isna().all()
    assert targets.iloc[0].target_end == source.event_timestamp.iloc[0] + pd.Timedelta(
        3, unit="D"
    )
    assert len(targets.dropna(subset=list(RANGE_TARGETS))) == 228


def test_target_window_without_future_trading_has_no_label():
    source = candles().iloc[[0, 72, 73]].copy()
    source["event_timestamp"] = source.time + pd.Timedelta(1, unit="h")
    targets = build_range_targets(source)
    assert pd.isna(targets.iloc[0].target_low_1d)
    assert pd.isna(targets.iloc[0].target_high_2d)
    assert pd.notna(targets.iloc[0].target_high_3d)


def test_hourly_store_upserts_and_round_trips(tmp_path, monkeypatch):
    monkeypatch.setenv("DATA_HUB_FEAST_DATA_DIR", str(tmp_path))
    features = build_hourly_ohlcv_lags(candles())
    save_hourly_ohlcv_lags(tmp_path, features)
    save_hourly_ohlcv_lags(tmp_path, features)
    stored = read_offline(
        "hourly_ohlcv_lags",
        start=pd.Timestamp("2024-01-01", tz="UTC"),
        end=pd.Timestamp("2024-02-01", tz="UTC"),
        interval="CANDLE_INTERVAL_HOUR",
    )
    assert len(stored) == len(features)
    assert stored.close_pct_change_1d.tolist() == features.close_pct_change_1d.tolist()


def test_timestamp_metadata_is_ignored_by_hourly_input_selector():
    features = build_hourly_ohlcv_lags(candles())
    expected = hourly_model_inputs(features)
    changed = features.assign(
        time=1e18, event_timestamp="2099-01-01", target_end=123, close=1e9
    )
    pd.testing.assert_frame_equal(expected, hourly_model_inputs(changed))
