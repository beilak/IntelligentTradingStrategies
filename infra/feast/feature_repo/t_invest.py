from pathlib import Path

import pyarrow as pa
import pyarrow.parquet as pq
from feast import Entity, FeatureView, Field, FileSource
from feast.types import Bool, Float64, Int64, String, UnixTimestamp
from feast.value_type import ValueType

instrument = Entity(name="instrument", join_keys=["figi"], value_type=ValueType.STRING)
candle_interval = Entity(name="candle_interval", value_type=ValueType.STRING)

prices_source = FileSource(
    name="t_invest_prices_source",
    path="data/t_invest_prices",
    timestamp_field="event_timestamp",
)
dividends_source = FileSource(
    name="t_invest_dividends_source",
    path="data/t_invest_dividends",
    timestamp_field="event_timestamp",
)
daily_ohlc_changes_source = FileSource(
    name="t_invest_daily_ohlc_changes_source",
    path="data/t_invest_daily_ohlc_changes",
    timestamp_field="event_timestamp",
)

prices = FeatureView(
    name="t_invest_prices",
    entities=[instrument, candle_interval],
    source=prices_source,
    schema=[
        Field(name="figi", dtype=String),
        Field(name="candle_interval", dtype=String),
        Field(name="time", dtype=UnixTimestamp),
        Field(name="open", dtype=Float64),
        Field(name="high", dtype=Float64),
        Field(name="low", dtype=Float64),
        Field(name="close", dtype=Float64),
        Field(name="volume", dtype=Int64),
        Field(name="volume_buy", dtype=Int64),
        Field(name="volume_sell", dtype=Int64),
        Field(name="candle_source", dtype=Int64),
        Field(name="is_complete", dtype=Bool),
    ],
)

dividends = FeatureView(
    name="t_invest_dividends",
    entities=[instrument],
    source=dividends_source,
    schema=[
        Field(name="figi", dtype=String),
        Field(name="payment_date", dtype=UnixTimestamp),
        Field(name="declared_date", dtype=UnixTimestamp),
        Field(name="last_buy_date", dtype=UnixTimestamp),
        Field(name="record_date", dtype=UnixTimestamp),
        Field(name="created_at", dtype=UnixTimestamp),
        Field(name="dividend_net", dtype=Float64),
        Field(name="close_price", dtype=Float64),
        Field(name="yield_value", dtype=Float64),
        Field(name="dividend_type", dtype=String),
        Field(name="regularity", dtype=String),
    ],
)

daily_ohlc_changes = FeatureView(
    name="t_invest_daily_ohlc_changes",
    entities=[instrument, candle_interval],
    source=daily_ohlc_changes_source,
    schema=[
        Field(name="figi", dtype=String),
        Field(name="candle_interval", dtype=String),
        Field(name="time", dtype=UnixTimestamp),
        Field(name="previous_time", dtype=UnixTimestamp),
        Field(name="open_pct_change_1d", dtype=Float64),
        Field(name="high_pct_change_1d", dtype=Float64),
        Field(name="low_pct_change_1d", dtype=Float64),
        Field(name="close_pct_change_1d", dtype=Float64),
    ],
)

hourly_ohlcv_lags = FeatureView(
    name="t_invest_hourly_ohlcv_lags",
    entities=[instrument, candle_interval],
    source=FileSource(
        name="t_invest_hourly_ohlcv_lags_source",
        path="data/t_invest_hourly_ohlcv_lags",
        timestamp_field="event_timestamp",
    ),
    schema=[
        Field(name="figi", dtype=String),
        Field(name="candle_interval", dtype=String),
        Field(name="time", dtype=UnixTimestamp),
        Field(name="weekday", dtype=Int64),
        Field(name="hour", dtype=Int64),
        *[
            Field(name=f"{column}_pct_change_{days}d", dtype=Float64)
            for days in range(1, 8)
            for column in ("open", "high", "low", "close", "volume")
        ],
    ],
)


if __name__ == "__main__":
    # A FileSource needs a Parquet schema to serve queries before its first load.
    arrow_types = {
        String: pa.string(),
        Int64: pa.int64(),
        Float64: pa.float64(),
        Bool: pa.bool_(),
        UnixTimestamp: pa.timestamp("ns", tz="UTC"),
    }
    for view in (prices, dividends, daily_ohlc_changes, hourly_ohlcv_lags):
        source = view.batch_source
        directory = Path(source.path)
        directory.mkdir(parents=True, exist_ok=True)
        if any(directory.glob("*.parquet")):
            continue
        fields = {field.name: arrow_types[field.dtype] for field in view.schema}
        fields[source.timestamp_field] = arrow_types[UnixTimestamp]
        staging = directory / ".empty.tmp"
        pq.write_table(pa.schema(fields).empty_table(), staging)
        staging.replace(directory / "empty.parquet")
