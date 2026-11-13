"""Mirror T-Invest reader results into the registered Feast file sources."""

import asyncio
import os
from pathlib import Path

import pandas as pd
from t_tech.invest import CandleInterval

from .t_invest_data_readers.utils import MARKET_TIME_ZONE, candle_interval_step

PRICE_TYPES = {
    "figi": "string",
    "open": "float64",
    "high": "float64",
    "low": "float64",
    "close": "float64",
    "volume": "Int64",
    "volume_buy": "Int64",
    "volume_sell": "Int64",
    "candle_source": "Int64",
    "is_complete": "boolean",
}
DIVIDEND_TYPES = {
    "figi": "string",
    "dividend_net": "float64",
    "close_price": "float64",
    "yield_value": "float64",
    "dividend_type": "string",
    "regularity": "string",
}
DIVIDEND_DATES = (
    "payment_date",
    "declared_date",
    "last_buy_date",
    "record_date",
    "created_at",
)


def _market_times(values: pd.Series) -> pd.Series:
    times = pd.to_datetime(values, format="mixed")
    if times.dt.tz is None:
        return times.dt.tz_localize(MARKET_TIME_ZONE)
    return times.dt.tz_convert(MARKET_TIME_ZONE)


def _upsert_partition(path: Path, rows: pd.DataFrame, keys: list[str]) -> None:
    # Each partition has one writer at a time, including across backend workers.
    # The hidden staging file lives on the same volume as the published file.
    import fcntl

    with path.with_name(f".{path.stem}.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        previous = pd.read_parquet(path, engine="pyarrow") if path.exists() else None
        if previous is not None:
            rows = pd.concat([previous, rows], ignore_index=True)
        if "is_complete" in rows:
            # A stale partial candle from another request must not replace a close.
            rows = rows.sort_values("is_complete", kind="stable", na_position="first")
        rows = rows.drop_duplicates(keys, keep="last").sort_values(
            keys, ignore_index=True
        )
        if previous is not None and rows.equals(previous):
            return
        staging = path.with_name(f".{path.name}.tmp")
        try:
            rows.to_parquet(staging, index=False, engine="pyarrow")
            staging.replace(path)
        finally:
            staging.unlink(missing_ok=True)


def _write_months(
    directory: Path, rows: pd.DataFrame, keys: list[str], prefix: str = ""
) -> None:
    if rows[keys].isna().any().any():
        raise ValueError(f"Missing event timestamp or entity key for {directory.name}")
    directory.mkdir(parents=True, exist_ok=True)
    for month, partition in rows.groupby(rows["event_timestamp"].dt.strftime("%Y-%m")):
        _upsert_partition(directory / f"{prefix}{month}.parquet", partition, keys)


def _write_prices(root: Path, prices: pd.DataFrame, interval: CandleInterval) -> None:
    rows = prices.reindex(columns=PRICE_TYPES).astype(PRICE_TYPES)
    starts = _market_times(prices["time"])
    rows["time"] = starts.dt.tz_convert("UTC")
    # OHLCV describes the whole candle. Use its end for point-in-time joins.
    rows["event_timestamp"] = (starts + candle_interval_step(interval)).dt.tz_convert(
        "UTC"
    )
    rows["candle_interval"] = pd.Series(interval.name, index=rows.index, dtype="string")
    _write_months(
        root / "t_invest_prices",
        rows,
        ["figi", "candle_interval", "event_timestamp"],
        prefix=f"{interval.name}-",
    )


def _write_dividends(root: Path, dividends: pd.DataFrame) -> None:
    rows = dividends.reindex(columns=DIVIDEND_TYPES).astype(DIVIDEND_TYPES)
    dates = dividends.reindex(columns=DIVIDEND_DATES)
    for column in DIVIDEND_DATES:
        rows[column] = _market_times(dates[column]).dt.tz_convert("UTC")
    rows["event_timestamp"] = rows["payment_date"]
    _write_months(root / "t_invest_dividends", rows, ["figi", "event_timestamp"])


async def save_prices(prices: pd.DataFrame, interval: CandleInterval) -> None:
    root = os.getenv("TINVEST_FEAST_DATA_DIR")
    if root and not prices.empty:
        await asyncio.to_thread(_write_prices, Path(root), prices, interval)


async def save_dividends(dividends: pd.DataFrame) -> None:
    root = os.getenv("TINVEST_FEAST_DATA_DIR")
    if root and not dividends.empty:
        await asyncio.to_thread(_write_dividends, Path(root), dividends)
