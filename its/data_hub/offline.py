"""Read the Data Hub's registered Feast offline tables through a fixed catalog.

These are event-time range reads of mirrored source rows, not Feast historical
point-in-time joins. In particular, a dividend payment date does not establish
when a dividend announcement became available to a model.
"""

import os
from datetime import datetime
from pathlib import Path

import pandas as pd
import pyarrow as pa
import pyarrow.dataset as ds

from its.data_hub.schema import DAILY_OHLC_CHANGE_SCHEMA, HOURLY_OHLCV_SCHEMA

DEFAULT_FEAST_DATA_DIR = "/opt/app-root/src/feature_repo/data"
SUPPORTED_INTERVALS = (
    "CANDLE_INTERVAL_1_MIN",
    "CANDLE_INTERVAL_5_MIN",
    "CANDLE_INTERVAL_15_MIN",
    "CANDLE_INTERVAL_HOUR",
    "CANDLE_INTERVAL_DAY",
    "CANDLE_INTERVAL_WEEK",
    "CANDLE_INTERVAL_MONTH",
)

_SCHEMAS = {
    "prices": {
        "figi": "string",
        "event_timestamp": "datetime64[ns, UTC]",
        "time": "datetime64[ns, UTC]",
        "candle_interval": "string",
        "open": "float64",
        "high": "float64",
        "low": "float64",
        "close": "float64",
        "volume": "Int64",
        "volume_buy": "Int64",
        "volume_sell": "Int64",
        "candle_source": "Int64",
        "is_complete": "boolean",
    },
    "dividends": {
        "figi": "string",
        "event_timestamp": "datetime64[ns, UTC]",
        "payment_date": "datetime64[ns, UTC]",
        "declared_date": "datetime64[ns, UTC]",
        "last_buy_date": "datetime64[ns, UTC]",
        "record_date": "datetime64[ns, UTC]",
        "created_at": "datetime64[ns, UTC]",
        "dividend_net": "float64",
        "close_price": "float64",
        "yield_value": "float64",
        "dividend_type": "string",
        "regularity": "string",
    },
    "daily_ohlc_changes": DAILY_OHLC_CHANGE_SCHEMA,
    "hourly_ohlcv_lags": HOURLY_OHLCV_SCHEMA,
}
_IDENTIFIERS = {
    "daily_ohlc_changes": ("figi", "event_timestamp", "time", "candle_interval"),
    "prices": ("figi", "event_timestamp", "time", "candle_interval"),
    "dividends": ("figi", "event_timestamp"),
    "hourly_ohlcv_lags": ("figi", "event_timestamp", "time", "candle_interval"),
}


class OfflineDataUnavailableError(RuntimeError):
    """The configured Feast mirror has not been populated or cannot be read."""


def offline_catalog() -> list[dict[str, object]]:
    """Describe the registered, supported offline datasets."""
    return [
        {
            "name": name,
            "source": "feast",
            "feature_view": f"t_invest_{name}",
            "time_column": "event_timestamp",
            "entity_columns": ["figi"],
            "identifiers": list(_IDENTIFIERS[name]),
            "features": [
                column for column in schema if column not in _IDENTIFIERS[name]
            ],
            "schema": dict(schema),
        }
        for name, schema in _SCHEMAS.items()
    ]


def _utc_bound(value: datetime, name: str) -> pd.Timestamp:
    try:
        timestamp = pd.Timestamp(value)
    except (TypeError, ValueError) as error:
        raise ValueError(f"{name} must be a timezone-aware timestamp.") from error
    if pd.isna(timestamp) or timestamp.tzinfo is None:
        raise ValueError(f"{name} must be a timezone-aware timestamp.")
    return timestamp.tz_convert("UTC")


def read_offline(
    dataset: str,
    *,
    start: datetime,
    end: datetime,
    features: list[str] | None = None,
    figis: list[str] | None = None,
    interval: str = "CANDLE_INTERVAL_DAY",
    is_complete: bool = True,
) -> pd.DataFrame:
    """Return rows with ``start <= event_timestamp < end`` in stable time order.

    Bounds must include a timezone. Features, entity and time fields are
    projected at the Parquet scan; the period, FIGIs, interval and completion
    flag are pushed down into the same scan. ``is_complete=False`` includes
    both completed and partial candles, matching the live Data Hub endpoint.
    """
    if dataset not in _SCHEMAS:
        raise ValueError(
            f"Unknown offline dataset. Choose from: {', '.join(_SCHEMAS)}."
        )
    schema = _SCHEMAS[dataset]
    identifiers = _IDENTIFIERS[dataset]
    if features is not None and (
        not isinstance(features, list)
        or any(not isinstance(feature, str) for feature in features)
    ):
        raise ValueError("features must be a list of column names.")
    selected = (
        [column for column in schema if column not in identifiers]
        if features is None
        else features
    )
    unknown = [feature for feature in selected if feature not in schema]
    if unknown:
        raise ValueError(f"Unknown features for {dataset}: {', '.join(unknown)}")
    if figis is not None and (
        not isinstance(figis, list)
        or not figis
        or any(not isinstance(figi, str) or not figi.strip() for figi in figis)
    ):
        raise ValueError("figis must be a nonempty list of instrument FIGIs.")
    if dataset != "dividends" and interval not in SUPPORTED_INTERVALS:
        raise ValueError(f"Unsupported candle interval: {interval}")
    if dataset == "daily_ohlc_changes" and interval != "CANDLE_INTERVAL_DAY":
        raise ValueError("daily_ohlc_changes supports only CANDLE_INTERVAL_DAY.")
    if dataset == "hourly_ohlcv_lags" and interval != "CANDLE_INTERVAL_HOUR":
        raise ValueError("hourly_ohlcv_lags supports only CANDLE_INTERVAL_HOUR.")
    start_utc = _utc_bound(start, "start")
    end_utc = _utc_bound(end, "end")
    if start_utc >= end_utc:
        raise ValueError("start must be before end.")

    root = (
        os.environ.get("DATA_HUB_FEAST_DATA_DIR", "").strip()
        or os.environ.get("TINVEST_FEAST_DATA_DIR", "").strip()
        or DEFAULT_FEAST_DATA_DIR
    )
    directory = Path(root) / f"t_invest_{dataset}"
    if not directory.is_dir() or not any(directory.glob("*.parquet")):
        if dataset == "daily_ohlc_changes":
            raise OfflineDataUnavailableError(
                "Feast daily_ohlc_changes is unavailable. Run the "
                "jobs.load_daily_ohlc_changes ingestion job for the requested history."
            )
        raise OfflineDataUnavailableError(
            f"Feast offline dataset '{dataset}' is unavailable. Configure "
            "TINVEST_FEAST_DATA_DIR, load the requested history through Data Hub, "
            "and ensure DATA_HUB_FEAST_DATA_DIR points to that shared mirror."
        )

    columns = list(dict.fromkeys([*identifiers, *selected]))
    timestamp_type = pa.timestamp("ns", tz="UTC")
    query = (
        ds.field("event_timestamp") >= pa.scalar(start_utc, type=timestamp_type)
    ) & (ds.field("event_timestamp") < pa.scalar(end_utc, type=timestamp_type))
    if figis is not None:
        query &= ds.field("figi").isin(figis)
    if dataset != "dividends":
        query &= ds.field("candle_interval") == interval
        if dataset == "prices" and is_complete:
            query &= ds.field("is_complete") == pa.scalar(True)
    try:
        parquet = ds.dataset(directory, format="parquet")
        rows = parquet.to_table(columns=columns, filter=query).to_pandas()
    except (OSError, pa.ArrowInvalid, pa.ArrowTypeError) as error:
        raise OfflineDataUnavailableError(
            f"Feast offline dataset '{dataset}' could not be read. "
            "Check its Parquet schema and shared volume configuration."
        ) from error
    return rows.sort_values(
        ["event_timestamp", "figi"], kind="stable", ignore_index=True
    )
