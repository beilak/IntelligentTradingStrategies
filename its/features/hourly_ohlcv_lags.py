"""Causal hourly OHLCV changes at 1–7 elapsed-day lookbacks."""

from pathlib import Path

import numpy as np
import pandas as pd

from its.data_hub.schema import HOURLY_OHLCV_SCHEMA

FEATURE_VIEW = "t_invest_hourly_ohlcv_lags"
OHLCV = ("open", "high", "low", "close", "volume")
HOUR = pd.Timedelta(1, unit="h")


def completed_hourly_candles(candles: pd.DataFrame) -> pd.DataFrame:
    """Validate and order completed source candles without filling market gaps."""
    if candles.empty:
        return candles.copy()
    required = {"figi", "time", "is_complete", *OHLCV}
    if not required.issubset(candles.columns):
        raise ValueError(
            f"Missing candle fields: {sorted(required - set(candles.columns))}"
        )
    rows = candles.loc[candles["is_complete"].eq(True)].copy()
    if rows.empty:
        return rows
    times = rows["time"].map(pd.Timestamp)
    if times.isna().any() or any(t.tzinfo is None for t in times):
        raise ValueError("Hourly timestamps must be present and timezone-aware.")
    rows["time"] = pd.to_datetime(times, utc=True)
    if rows["figi"].isna().any() or rows["figi"].astype(str).str.strip().eq("").any():
        raise ValueError("Hourly candle FIGIs must be present.")
    if rows.duplicated(["figi", "time"]).any():
        raise ValueError("Duplicate hourly candles.")
    if (
        "candle_interval" in rows
        and not rows["candle_interval"].eq("CANDLE_INTERVAL_HOUR").all()
    ):
        raise ValueError("Expected hourly candles.")
    rows[list(OHLCV)] = rows[list(OHLCV)].astype("float64")
    if not np.isfinite(rows[list(OHLCV)].to_numpy()).all():
        raise ValueError("OHLCV values must be finite.")
    if rows[list(OHLCV[:-1])].le(0).any().any() or rows.volume.lt(0).any():
        raise ValueError("Prices must be positive and volume non-negative.")
    if (rows.low > rows[["open", "close"]].min(axis=1)).any() or (
        rows.high < rows[["open", "close"]].max(axis=1)
    ).any():
        raise ValueError("OHLC high/low values do not contain open and close.")
    rows["event_timestamp"] = rows["time"] + HOUR
    rows["candle_interval"] = "CANDLE_INTERVAL_HOUR"
    return rows.sort_values(["figi", "time"], ignore_index=True)


def build_hourly_ohlcv_lags(candles: pd.DataFrame) -> pd.DataFrame:
    """Compute percentage changes against the last candle available at t-N*24h.

    No future candle can be used for a reference. Weekends and closures use the
    latest earlier observation. Rows with less than seven days of context are
    omitted. A zero reference volume produces NaN (undefined percentage change),
    to be imputed using training data only. Weekday/hour are Moscow candle-start
    calendar markers, not epoch timestamp features.
    """
    empty = pd.DataFrame(
        {name: pd.Series(dtype=dtype) for name, dtype in HOURLY_OHLCV_SCHEMA.items()}
    )
    rows = completed_hourly_candles(candles)
    if rows.empty:
        return empty
    results = []
    for _, group in rows.groupby("figi", sort=False):
        group = group.reset_index(drop=True)
        events = pd.DatetimeIndex(group.event_timestamp)
        output = group[["figi", "time", "event_timestamp", "candle_interval"]].copy()
        context = np.ones(len(group), dtype=bool)
        for days in range(1, 8):
            indices = (
                events.searchsorted(events - pd.Timedelta(days, unit="D"), side="right")
                - 1
            )
            context &= indices >= 0
            for column in OHLCV:
                current = group[column].to_numpy()
                previous = current[np.maximum(indices, 0)]
                values = np.full(len(group), np.nan)
                valid = (indices >= 0) & (previous != 0)
                np.divide(current, previous, out=values, where=valid)
                output[f"{column}_pct_change_{days}d"] = (values - 1) * 100
        market_time = group.time.dt.tz_convert("Europe/Moscow")
        output["weekday"] = market_time.dt.dayofweek + 1
        output["hour"] = market_time.dt.hour
        results.append(output.loc[context])
    result = (
        pd.concat(results, ignore_index=True)
        .reindex(columns=HOURLY_OHLCV_SCHEMA)
        .astype(HOURLY_OHLCV_SCHEMA)
    )
    return result.sort_values(["event_timestamp", "figi"], ignore_index=True)


def save_hourly_ohlcv_lags(root: Path, features: pd.DataFrame) -> None:
    from its.data_loader.feast_store import _write_months

    if not features.empty:
        _write_months(
            root / FEATURE_VIEW,
            features.astype(HOURLY_OHLCV_SCHEMA),
            ["figi", "candle_interval", "event_timestamp"],
            prefix="CANDLE_INTERVAL_HOUR-",
        )
