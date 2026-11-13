from datetime import datetime

import pandas as pd
import pytest

from its.data_hub.offline import (
    OfflineDataUnavailableError,
    offline_catalog,
    read_offline,
)

START = datetime.fromisoformat("2025-01-01T00:00:00+00:00")
END = datetime.fromisoformat("2025-01-05T00:00:00+00:00")
DAY = "CANDLE_INTERVAL_DAY"


def price_rows() -> pd.DataFrame:
    events = pd.to_datetime(
        [
            "2025-01-01T21:00:00Z",
            "2025-01-02T21:00:00Z",
            "2025-01-03T21:00:00Z",
            "2025-01-02T21:00:00Z",
            "2025-01-02T21:00:00Z",
        ]
    )
    return pd.DataFrame(
        {
            "figi": pd.Series(["A", "A", "A", "B", "A"], dtype="string"),
            "event_timestamp": events,
            "time": events - pd.Timedelta(24, unit="h"),
            "candle_interval": pd.Series(
                [DAY, DAY, DAY, DAY, "CANDLE_INTERVAL_HOUR"], dtype="string"
            ),
            "open": [9.0, 10.0, 11.0, 19.0, 98.0],
            "high": [11.0, 12.0, 13.0, 21.0, 100.0],
            "low": [8.0, 9.0, 10.0, 18.0, 97.0],
            "close": [10.0, 11.0, 12.0, 20.0, 99.0],
            "volume": pd.Series([100, 110, 120, 200, 990], dtype="Int64"),
            "volume_buy": pd.Series([50] * 5, dtype="Int64"),
            "volume_sell": pd.Series([50] * 5, dtype="Int64"),
            "candle_source": pd.Series([1] * 5, dtype="Int64"),
            "is_complete": [True, True, False, True, True],
        }
    )


@pytest.fixture
def offline_prices(tmp_path, monkeypatch):
    monkeypatch.setenv("DATA_HUB_FEAST_DATA_DIR", str(tmp_path))
    directory = tmp_path / "t_invest_prices"
    directory.mkdir()
    # Distinct partitions also prove that filtering reads across files.
    rows = price_rows()
    rows.iloc[:2].to_parquet(directory / "part-1.parquet", index=False)
    rows.iloc[2:].to_parquet(directory / "part-2.parquet", index=False)
    # Writers publish via hidden temporary files, which are not valid Parquet.
    (directory / ".part-3.parquet.tmp").write_text("in progress")
    (directory / ".part-3.lock").touch()
    return directory


def test_catalog_describes_fixed_views_and_returns_independent_values():
    catalog = offline_catalog()
    assert [entry["name"] for entry in catalog] == [
        "prices",
        "dividends",
        "daily_ohlc_changes",
        "hourly_ohlcv_lags",
    ]
    prices, dividends, changes, hourly = catalog
    assert "volume_pct_change_7d" in hourly["features"]
    assert changes["feature_view"] == "t_invest_daily_ohlc_changes"
    assert "close_pct_change_1d" in changes["features"]
    assert prices["feature_view"] == "t_invest_prices"
    assert prices["time_column"] == "event_timestamp"
    assert prices["identifiers"] == [
        "figi",
        "event_timestamp",
        "time",
        "candle_interval",
    ]
    assert "close" in prices["features"]
    assert "figi" not in prices["features"]
    assert "time" not in prices["features"]
    assert dividends["schema"]["payment_date"] == "datetime64[ns, UTC]"
    prices["schema"]["close"] = "changed"
    prices["features"].clear()
    assert offline_catalog()[0]["schema"]["close"] == "float64"
    assert "close" in offline_catalog()[0]["features"]


def test_period_figi_interval_and_completion_filters_with_projection(offline_prices):
    result = read_offline(
        "prices",
        start=datetime.fromisoformat("2025-01-03T00:00:00+03:00"),
        end=datetime.fromisoformat("2025-01-04T00:00:00+03:00"),
        figis=["A"],
        features=["close", "volume"],
    )
    assert result.columns.tolist() == [
        "figi",
        "event_timestamp",
        "time",
        "candle_interval",
        "close",
        "volume",
    ]
    assert result["close"].tolist() == [11.0]
    assert result["volume"].tolist() == [110]
    assert result["event_timestamp"].iloc[0] == pd.Timestamp("2025-01-02T21:00:00Z")


def test_end_boundary_is_exclusive_and_start_is_inclusive(offline_prices):
    result = read_offline(
        "prices",
        start=datetime.fromisoformat("2025-01-01T21:00:00+00:00"),
        end=datetime.fromisoformat("2025-01-02T21:00:00+00:00"),
        features=["close"],
    )
    assert result["close"].tolist() == [10.0]


def test_default_excludes_partial_candles_and_false_includes_both(offline_prices):
    complete = read_offline("prices", start=START, end=END, features=["close"])
    all_rows = read_offline(
        "prices", start=START, end=END, features=["close"], is_complete=False
    )
    hourly = read_offline(
        "prices",
        start=START,
        end=END,
        features=["close"],
        interval="CANDLE_INTERVAL_HOUR",
    )
    assert complete["close"].tolist() == [10.0, 11.0, 20.0]
    assert all_rows["close"].tolist() == [10.0, 11.0, 20.0, 12.0]
    assert hourly["close"].tolist() == [99.0]


@pytest.mark.parametrize("empty_dataset", [False, True])
def test_empty_dataset_or_unmatched_filter_preserves_typed_columns(
    tmp_path, monkeypatch, empty_dataset
):
    monkeypatch.setenv("DATA_HUB_FEAST_DATA_DIR", str(tmp_path))
    directory = tmp_path / "t_invest_prices"
    directory.mkdir()
    rows = price_rows()
    if empty_dataset:
        rows = rows.iloc[:0]
    rows.to_parquet(directory / "data.parquet", index=False)
    result = read_offline(
        "prices", start=START, end=END, features=["close"], figis=["missing"]
    )
    assert result.empty
    assert result.columns.tolist() == [
        "figi",
        "event_timestamp",
        "time",
        "candle_interval",
        "close",
    ]
    assert str(result["event_timestamp"].dtype) == "datetime64[ns, UTC]"
    assert result["close"].dtype == "float64"


def test_dividends_use_payment_event_time_without_candle_columns(tmp_path, monkeypatch):
    monkeypatch.delenv("DATA_HUB_FEAST_DATA_DIR", raising=False)
    monkeypatch.setenv("TINVEST_FEAST_DATA_DIR", str(tmp_path))
    directory = tmp_path / "t_invest_dividends"
    directory.mkdir()
    events = pd.to_datetime(["2025-01-01T21:00:00Z", "2025-01-03T21:00:00Z"])
    pd.DataFrame(
        {
            "figi": ["A", "B"],
            "event_timestamp": events,
            "payment_date": events,
            "dividend_net": [2.5, 4.0],
        }
    ).to_parquet(directory / "data.parquet", index=False)
    result = read_offline(
        "dividends",
        start=START,
        end=END,
        figis=["B"],
        features=["dividend_net", "payment_date"],
    )
    assert result.columns.tolist() == [
        "figi",
        "event_timestamp",
        "dividend_net",
        "payment_date",
    ]
    assert result["dividend_net"].tolist() == [4.0]
    assert result["payment_date"].equals(result["event_timestamp"])


@pytest.mark.parametrize(
    "dataset",
    ["missing", "../prices", "/tmp", "prices/../dividends", "t_invest_prices"],
)
def test_unknown_and_path_like_dataset_names_are_rejected(dataset):
    with pytest.raises(ValueError, match="Unknown offline dataset"):
        read_offline(dataset, start=START, end=END)


@pytest.mark.parametrize(
    ("options", "message"),
    [
        ({"features": ["../secret"]}, "Unknown features"),
        ({"features": "close"}, "features must be a list"),
        ({"features": [42]}, "features must be a list"),
        ({"figis": []}, "figis must be a nonempty list"),
        ({"figis": "A"}, "figis must be a nonempty list"),
        ({"interval": "daily"}, "Unsupported candle interval"),
        ({"start": START.replace(tzinfo=None)}, "timezone-aware"),
        ({"end": pd.NaT}, "timezone-aware"),
        ({"start": END}, "start must be before end"),
    ],
)
def test_invalid_queries_fail_before_reading_the_filesystem(options, message):
    arguments = {"start": START, "end": END, **options}
    with pytest.raises(ValueError, match=message):
        read_offline("prices", **arguments)


@pytest.mark.parametrize("corrupt", [False, True])
def test_missing_or_corrupt_mirror_has_clear_unavailable_error(
    tmp_path, monkeypatch, corrupt
):
    monkeypatch.setenv("DATA_HUB_FEAST_DATA_DIR", str(tmp_path))
    if corrupt:
        directory = tmp_path / "t_invest_prices"
        directory.mkdir()
        (directory / "data.parquet").write_bytes(b"not parquet")
    with pytest.raises(
        OfflineDataUnavailableError, match="Feast offline dataset 'prices'"
    ):
        read_offline("prices", start=START, end=END)
