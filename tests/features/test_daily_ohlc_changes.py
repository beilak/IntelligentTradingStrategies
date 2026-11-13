import numpy as np
import pandas as pd
import pytest

from its.data_hub.offline import read_offline
from its.data_hub.schema import DAILY_OHLC_CHANGE_SCHEMA
from its.features.daily_ohlc_changes import (
    build_daily_ohlc_changes,
    save_daily_ohlc_changes,
)


def candles():
    return pd.DataFrame(
        {
            "figi": ["A", "B", "A", "B", "A"],
            "time": pd.to_datetime(
                ["2025-01-03", "2025-01-03", "2025-01-06", "2025-01-06", "2025-01-07"]
            )
            .tz_localize("Europe/Moscow")
            .tz_convert("UTC"),
            "open": [100.0, 200.0, 105.0, 180.0, 110.0],
            "high": [120.0, 240.0, 132.0, 264.0, 140.0],
            "low": [80.0, 160.0, 76.0, 176.0, 85.0],
            "close": [100.0, 200.0, 110.0, 220.0, 120.0],
            "is_complete": [True, True, True, True, False],
        }
    )


def test_percentage_changes_skip_weekends_and_separate_instruments():
    result = build_daily_ohlc_changes(candles().iloc[::-1])
    assert result["figi"].tolist() == ["A", "B"]
    assert result["open_pct_change_1d"].tolist() == pytest.approx([5, -10])
    assert result["high_pct_change_1d"].tolist() == pytest.approx([10, 10])
    assert result["low_pct_change_1d"].tolist() == pytest.approx([-5, 10])
    assert result["close_pct_change_1d"].tolist() == pytest.approx([10, 10])
    assert result["previous_time"].iloc[0] == pd.Timestamp(
        "2025-01-03", tz="Europe/Moscow"
    )
    assert result["event_timestamp"].iloc[0] == pd.Timestamp(
        "2025-01-07", tz="Europe/Moscow"
    )
    assert result.columns.tolist() == list(DAILY_OHLC_CHANGE_SCHEMA)


def test_future_candles_do_not_change_earlier_features():
    history = candles()
    original = build_daily_ohlc_changes(history)
    future = history.iloc[-1:].assign(is_complete=True, open=1e5, high=2e5)
    updated = build_daily_ohlc_changes(pd.concat([history.iloc[:-1], future]))
    pd.testing.assert_frame_equal(original, updated.iloc[:2].reset_index(drop=True))


@pytest.mark.parametrize(
    "frame", [pd.DataFrame(), candles().iloc[:2], candles().assign(is_complete=False)]
)
def test_no_predecessor_or_completed_data_returns_typed_empty_frame(frame):
    result = build_daily_ohlc_changes(frame)
    assert result.empty
    assert result.columns.tolist() == list(DAILY_OHLC_CHANGE_SCHEMA)
    assert str(result["event_timestamp"].dtype) == "datetime64[ns, UTC]"


@pytest.mark.parametrize("value", [None, np.nan, np.inf, "bad"])
def test_invalid_prices_are_rejected(value):
    frame = candles().astype({"close": object})
    frame.loc[0, "close"] = value
    with pytest.raises((ValueError, TypeError)):
        build_daily_ohlc_changes(frame)


def test_zero_denominator_is_rejected():
    frame = candles()
    frame.loc[0, "open"] = 0
    with pytest.raises(ValueError, match="zero previous"):
        build_daily_ohlc_changes(frame)


@pytest.mark.parametrize(
    "kind", ["duplicate", "naive", "missing_time", "missing_figi", "interval"]
)
def test_bad_entities_times_and_intervals_are_rejected(kind):
    frame = candles()
    if kind == "duplicate":
        frame = pd.concat([frame, frame.iloc[:1]])
    elif kind == "naive":
        frame["time"] = frame["time"].dt.tz_localize(None)
    elif kind == "missing_time":
        frame.loc[0, "time"] = pd.NaT
    elif kind == "missing_figi":
        frame.loc[0, "figi"] = None
    else:
        frame["candle_interval"] = "CANDLE_INTERVAL_HOUR"
    with pytest.raises(ValueError):
        build_daily_ohlc_changes(frame)


def test_upserts_and_offline_reader_round_trip(tmp_path, monkeypatch):
    monkeypatch.setenv("DATA_HUB_FEAST_DATA_DIR", str(tmp_path))
    features = build_daily_ohlc_changes(candles())
    save_daily_ohlc_changes(tmp_path, features)
    save_daily_ohlc_changes(tmp_path, features)
    revised = features.iloc[:1].assign(close_pct_change_1d=12.5)
    save_daily_ohlc_changes(tmp_path, revised)
    result = read_offline(
        "daily_ohlc_changes",
        start=pd.Timestamp("2025-01-07", tz="Europe/Moscow").to_pydatetime(),
        end=pd.Timestamp("2025-01-08", tz="Europe/Moscow").to_pydatetime(),
        features=["close_pct_change_1d", "previous_time"],
        figis=["A"],
    )
    assert result["close_pct_change_1d"].tolist() == [12.5]
    assert len(pd.read_parquet(tmp_path / "t_invest_daily_ohlc_changes")) == 2
    assert len(list((tmp_path / "t_invest_daily_ohlc_changes").glob("*.parquet"))) == 1


def test_non_daily_offline_queries_fail_before_scanning():
    with pytest.raises(ValueError, match="only CANDLE_INTERVAL_DAY"):
        read_offline(
            "daily_ohlc_changes",
            start=pd.Timestamp("2025-01-01", tz="UTC"),
            end=pd.Timestamp("2025-02-01", tz="UTC"),
            interval="CANDLE_INTERVAL_HOUR",
        )
