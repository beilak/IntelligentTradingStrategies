"""Fields exposed by Data Hub source adapters and stored feature groups."""

HOURLY_OHLCV_FEATURES = tuple(
    f"{column}_pct_change_{days}d"
    for days in range(1, 8)
    for column in ("open", "high", "low", "close", "volume")
) + ("weekday", "hour")

HOURLY_OHLCV_SCHEMA = {
    "figi": "string",
    "event_timestamp": "datetime64[ns, UTC]",
    "time": "datetime64[ns, UTC]",
    "candle_interval": "string",
    **{name: "float64" for name in HOURLY_OHLCV_FEATURES[:-2]},
    "weekday": "Int64",
    "hour": "Int64",
}

DAILY_OHLC_CHANGE_SCHEMA = {
    "figi": "string",
    "event_timestamp": "datetime64[ns, UTC]",
    "time": "datetime64[ns, UTC]",
    "previous_time": "datetime64[ns, UTC]",
    "candle_interval": "string",
    "open_pct_change_1d": "float64",
    "high_pct_change_1d": "float64",
    "low_pct_change_1d": "float64",
    "close_pct_change_1d": "float64",
}

DATASET_COLUMNS = {
    "prices": [
        "time",
        "figi",
        "ticker",
        "open",
        "high",
        "low",
        "close",
        "volume",
        "is_complete",
        "candle_source",
        "volume_buy",
        "volume_sell",
    ],
    "dividends": [
        "payment_date",
        "figi",
        "ticker",
        "dividend_net",
        "declared_date",
        "last_buy_date",
        "dividend_type",
        "record_date",
        "regularity",
        "close_price",
        "yield_value",
        "created_at",
    ],
}
