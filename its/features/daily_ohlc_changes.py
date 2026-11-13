"""Daily OHLC percentage changes, available after the current candle closes."""

from pathlib import Path

import numpy as np
import pandas as pd

from its.data_hub.schema import DAILY_OHLC_CHANGE_SCHEMA

OHLC = ("open", "high", "low", "close")
DATASET = "daily_ohlc_changes"
FEATURE_VIEW = "t_invest_daily_ohlc_changes"


def build_daily_ohlc_changes(candles: pd.DataFrame) -> pd.DataFrame:
    """Compute 100 * (current / previous - 1) within each FIGI.

    Input must be daily candles with timezone-aware timestamps, including any
    required predecessor history. Weekends are skipped, never filled. Rows with
    no predecessor are omitted. A value of 5.0 means a 5% increase.
    ``time`` is the current candle start, and the
    event timestamp is its end, matching Data Hub's daily price convention.
    """
    empty = pd.DataFrame(
        {
            name: pd.Series(dtype=dtype)
            for name, dtype in DAILY_OHLC_CHANGE_SCHEMA.items()
        }
    )
    if candles.empty:
        return empty
    required = {"figi", "time", "is_complete", *OHLC}
    if not required.issubset(candles.columns):
        raise ValueError(
            f"Missing candle columns: {sorted(required - set(candles.columns))}"
        )
    rows = candles.loc[candles["is_complete"].eq(True).fillna(False)].copy()
    if rows.empty:
        return empty
    if (
        "candle_interval" in rows
        and not rows["candle_interval"].eq("CANDLE_INTERVAL_DAY").all()
    ):
        raise ValueError("OHLC changes require daily candles.")
    if rows["figi"].isna().any() or rows["figi"].astype(str).str.strip().eq("").any():
        raise ValueError("Candle FIGIs must be present.")
    timestamps = rows["time"].map(pd.Timestamp)
    if timestamps.isna().any() or any(value.tzinfo is None for value in timestamps):
        raise ValueError("Candle timestamps must be present and timezone-aware.")
    rows["time"] = pd.to_datetime(timestamps, utc=True)
    if rows.duplicated(["figi", "time"]).any():
        raise ValueError("Expected one completed candle per FIGI and time.")
    for column in OHLC:
        rows[column] = pd.to_numeric(rows[column], errors="raise").astype("float64")
    if not np.isfinite(rows[list(OHLC)].to_numpy()).all():
        raise ValueError("OHLC prices must be finite and non-null.")
    rows = rows.sort_values(["figi", "time"], kind="stable")
    grouped = rows.groupby("figi", sort=False)
    output = rows[["figi", "time"]].copy()
    output["previous_time"] = grouped["time"].shift(1)
    output["event_timestamp"] = output["time"] + pd.Timedelta(days=1)
    output["candle_interval"] = "CANDLE_INTERVAL_DAY"
    previous = grouped[list(OHLC)].shift(1)
    if previous.eq(0).any().any():
        raise ValueError(
            "Cannot compute percentage changes from a zero previous price."
        )
    changes = (rows[list(OHLC)] / previous - 1) * 100
    for column in OHLC:
        output[f"{column}_pct_change_1d"] = changes[column]
    output = output.loc[output["previous_time"].notna()]
    if not np.isfinite(
        output[[f"{column}_pct_change_1d" for column in OHLC]].to_numpy()
    ).all():
        raise ValueError("Computed percentage changes must be finite.")
    output = output.reindex(columns=DAILY_OHLC_CHANGE_SCHEMA).astype(
        DAILY_OHLC_CHANGE_SCHEMA
    )
    return output.sort_values(["event_timestamp", "figi"], ignore_index=True)


def save_daily_ohlc_changes(root: Path, features: pd.DataFrame) -> None:
    """Upsert monthly offline partitions; repeating a job preserves unique keys."""
    from its.data_loader.feast_store import _write_months

    if features.empty:
        return
    rows = features.reindex(columns=DAILY_OHLC_CHANGE_SCHEMA).astype(
        DAILY_OHLC_CHANGE_SCHEMA
    )
    _write_months(
        root / FEATURE_VIEW,
        rows,
        ["figi", "candle_interval", "event_timestamp"],
        prefix="CANDLE_INTERVAL_DAY-",
    )
