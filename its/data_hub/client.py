"""A small pandas client; connections and credentials belong to the runtime."""

from __future__ import annotations

import os
from collections.abc import Sequence
from datetime import date
from pathlib import Path
from typing import NamedTuple, Self

import pandas as pd
import requests

from its.data_hub.schema import (
    DAILY_OHLC_CHANGE_SCHEMA,
    DATASET_COLUMNS,
    HOURLY_OHLCV_SCHEMA,
)

DateLike = str | date
DEFAULT_INTERVAL = "CANDLE_INTERVAL_DAY"
MARKET_TIME_ZONE = "Europe/Moscow"

_DATE_COLUMNS = {
    "time",
    "event_timestamp",
    "payment_date",
    "declared_date",
    "last_buy_date",
    "record_date",
    "created_at",
    "previous_time",
}


class DataHubError(RuntimeError):
    """A Data Hub request failed; no credentials are included in the message."""


class TrainTest(NamedTuple):
    train: pd.DataFrame
    test: pd.DataFrame


def _day(value: DateLike, name: str) -> date:
    try:
        # Date-only inputs keep live and offline queries on the same contract.
        return date.fromisoformat(str(value))
    except (TypeError, ValueError):
        raise ValueError(f"{name} must be an ISO date such as '2025-01-01'.") from None


def _names(values: str | Sequence[str] | None, name: str) -> list[str]:
    if values is None:
        return []
    result = [values] if isinstance(values, str) else list(values)
    if not result or any(not isinstance(v, str) or not v.strip() for v in result):
        raise ValueError(f"{name} must contain non-empty names.")
    return list(dict.fromkeys(v.strip() for v in result))


def _market_timestamp(value: object) -> pd.Timestamp:
    timestamp = pd.Timestamp(value)
    if not pd.isna(timestamp) and timestamp.tzinfo is None:
        timestamp = timestamp.tz_localize(MARKET_TIME_ZONE)
    return timestamp


class DataHub:
    """Load DataFrames using the notebook service's preconfigured Data Hub access.

    Dates are inclusive market dates (Europe/Moscow). ``source='datahub'`` uses
    the configured source adapters; ``source='feast'`` reads existing offline
    rows by event timestamp, with no broker request or point-in-time join.
    """

    def __init__(
        self,
        base_url: str | None = None,
        token: str | None = None,
        *,
        timeout: float = 180,
    ) -> None:
        self.base_url = (
            base_url
            or os.environ.get("DATA_BACKEND_BASE_URL")
            or "http://localhost:8080/api/data"
        ).rstrip("/")
        self._token = token
        self.timeout = timeout
        self._session = requests.Session()

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *_: object) -> None:
        self.close()

    def close(self) -> None:
        self._session.close()

    def _access_token(self) -> str:
        token = self._token or os.environ.get("DATA_HUB_TOKEN")
        if not token:
            token_file = os.environ.get("DATA_HUB_TOKEN_FILE")
            if token_file:
                try:
                    token = Path(token_file).read_text().strip()
                except OSError:
                    raise DataHubError(
                        "Notebook Data Hub access is unavailable. Recreate the "
                        "data-hub-access-init, data-backend and jupyter services."
                    ) from None
        if not token or not token.strip():
            raise DataHubError(
                "Data Hub access is not configured. In Compose, recreate "
                "data-hub-access-init, data-backend and jupyter. Outside Compose, "
                "set DATA_BACKEND_BASE_URL and DATA_HUB_TOKEN to an ITS access token."
            )
        return token.strip()

    def _get(self, path: str, params: dict[str, object] | None = None) -> dict:
        token = self._access_token()
        try:
            response = self._session.get(
                f"{self.base_url}/{path}",
                params=params,
                headers={"Authorization": f"Bearer {token}"},
                timeout=self.timeout,
                allow_redirects=False,
            )
        except requests.RequestException:
            raise DataHubError(
                "Could not reach Data Hub. Check that data-backend is running."
            ) from None
        if response.status_code != 200:
            if response.status_code == 401:
                message = "Data Hub rejected the configured access token."
            elif response.status_code == 403:
                message = (
                    "The configured identity lacks permission to read this dataset."
                )
            else:
                # Do not echo request headers, response bodies, or credential URLs.
                message = f"Data Hub request failed (HTTP {response.status_code})."
                try:
                    detail = response.json().get("detail")
                    if isinstance(detail, str):
                        message += f" {detail.replace(token, '[redacted]')[:500]}"
                except (ValueError, AttributeError):
                    pass
            raise DataHubError(message)
        try:
            payload = response.json()
        except ValueError:
            raise DataHubError("Data Hub returned an invalid JSON response.") from None
        if not isinstance(payload, dict) or not isinstance(payload.get("items"), list):
            raise DataHubError("Data Hub returned an invalid dataset response.")
        if any(not isinstance(row, dict) for row in payload["items"]):
            raise DataHubError("Data Hub returned an invalid dataset response.")
        return payload

    def catalog(self) -> pd.DataFrame:
        """Discover datasets, sources, identifiers and selectable feature names."""
        return pd.DataFrame(self._get("datasets")["items"])

    def load(
        self,
        dataset: str = "prices",
        *,
        start: DateLike,
        end: DateLike,
        features: str | Sequence[str] | None = None,
        figis: str | Sequence[str] | None = None,
        tickers: str | Sequence[str] | None = None,
        source: str = "datahub",
        interval: str = DEFAULT_INTERVAL,
        is_complete: bool = True,
        class_code: str = "TQBR",
        instrument_type: str = "stocks",
    ) -> pd.DataFrame:
        """Load selected fields, retaining entity and time columns.

        The Feast source requires FIGIs and uses candle-end event timestamps
        for prices. Missing observations stay missing; no filling or sampling
        is performed. Live source errors never silently fall back to offline data.
        """
        if dataset not in {*DATASET_COLUMNS, "daily_ohlc_changes", "hourly_ohlcv_lags"}:
            raise ValueError(
                "dataset must be 'prices', 'dividends' or 'daily_ohlc_changes'."
            )
        if source not in {"datahub", "feast"}:
            raise ValueError("source must be 'datahub' or 'feast'.")
        if dataset == "daily_ohlc_changes" and source != "feast":
            raise ValueError(
                "daily_ohlc_changes is a stored feature group; use source='feast'."
            )
        if dataset == "hourly_ohlcv_lags" and (
            source != "feast" or interval != "CANDLE_INTERVAL_HOUR"
        ):
            raise ValueError(
                "hourly_ohlcv_lags requires source='feast' and interval='CANDLE_INTERVAL_HOUR'."
            )
        if dataset == "daily_ohlc_changes" and interval != DEFAULT_INTERVAL:
            raise ValueError("daily_ohlc_changes supports only CANDLE_INTERVAL_DAY.")
        start_day, end_day = _day(start, "start"), _day(end, "end")
        if start_day > end_day:
            raise ValueError("start must be on or before end.")
        selected = _names(features, "features") if features is not None else None
        requested_figis = _names(figis, "figis")
        requested_tickers = _names(tickers, "tickers")
        if not requested_figis and not requested_tickers:
            raise ValueError("Pass at least one figi or ticker.")
        params: dict[str, object] = {
            "start_date": start_day.isoformat(),
            "end_date": end_day.isoformat(),
        }
        if requested_figis:
            params["figis"] = requested_figis
        if requested_tickers:
            params["tickers"] = requested_tickers
        if dataset != "dividends":
            params.update(interval=interval, is_complete=str(is_complete).lower())

        if source == "feast":
            if requested_tickers:
                raise ValueError("The Feast source uses figis; omit tickers.")
            if selected is not None:
                params["features"] = selected
            path = f"features/{dataset}"
            default_columns = ["figi", "event_timestamp"]
            if dataset != "dividends":
                default_columns += ["time", "candle_interval"]
            if dataset == "daily_ohlc_changes":
                default_columns = list(DAILY_OHLC_CHANGE_SCHEMA)
            if dataset == "hourly_ohlcv_lags":
                default_columns = list(HOURLY_OHLCV_SCHEMA)
        else:
            unknown = set(selected or []) - set(DATASET_COLUMNS[dataset])
            if unknown:
                raise ValueError(
                    f"Unknown {dataset} features: {', '.join(sorted(unknown))}"
                )
            params["class_code"] = class_code
            if dataset == "prices":
                params["instrument_type"] = instrument_type
            path = dataset
            default_columns = DATASET_COLUMNS[dataset]

        payload = self._get(path, params)
        columns = payload.get("columns", default_columns)
        frame = (
            pd.DataFrame(payload["items"])
            if payload["items"]
            else pd.DataFrame(columns=columns)
        )
        time_column = (
            "event_timestamp"
            if source == "feast"
            else "time" if dataset == "prices" else "payment_date"
        )
        required = {time_column, "figi"}
        if not frame.empty:
            required.update(selected or [])
        if not required.issubset(frame.columns):
            raise DataHubError(
                "Data Hub response is missing requested feature, entity or time columns."
            )
        if (
            frame["figi"].isna().any()
            or frame["figi"].astype(str).str.strip().eq("").any()
        ):
            raise DataHubError("Data Hub response contains missing entity identifiers.")
        if source == "datahub" and selected is not None:
            keys = ["time" if dataset == "prices" else "payment_date", "figi", "ticker"]
            frame = frame.reindex(columns=list(dict.fromkeys(keys + selected)))
        for column in frame.columns.intersection(list(_DATE_COLUMNS)):
            try:
                values = frame[column]
                # The live dividend adapter serializes naive Moscow dates.
                if source == "datahub" and dataset == "dividends":
                    values = values.map(_market_timestamp)
                frame[column] = pd.to_datetime(values, format="mixed", utc=True)
            except (ValueError, TypeError):
                raise DataHubError(
                    "Data Hub response contains invalid timestamps."
                ) from None
        if frame[time_column].isna().any():
            raise DataHubError("Data Hub response contains missing timestamps.")
        frame = frame.sort_values([time_column, "figi"], kind="stable").reset_index(
            drop=True
        )
        frame.attrs.update(dataset=dataset, source=source, time_column=time_column)
        return frame

    def prices(self, **kwargs: object) -> pd.DataFrame:
        """Shortcut for ``load('prices', ...)``."""
        return self.load("prices", **kwargs)

    def dividends(self, **kwargs: object) -> pd.DataFrame:
        """Shortcut for ``load('dividends', ...)``."""
        return self.load("dividends", **kwargs)

    @staticmethod
    def train_test(
        frame: pd.DataFrame,
        *,
        split: DateLike,
        time_column: str | None = None,
        target_time_column: str | None = None,
    ) -> TrainTest:
        """Split chronologically at market midnight, keeping equal times together.

        With ``target_time_column``, training rows whose future labels reach the
        test period are purged. Targets and features are supplied by the caller.
        """
        time_column = time_column or frame.attrs.get("time_column", "time")
        times = pd.to_datetime(frame[time_column], utc=True)
        if times.isna().any():
            raise ValueError("Cannot split rows with missing timestamps.")
        cutoff = pd.Timestamp(_day(split, "split"), tz=MARKET_TIME_ZONE).tz_convert(
            "UTC"
        )
        train_mask = times < cutoff
        if target_time_column is not None:
            target_times = pd.to_datetime(frame[target_time_column], utc=True)
            if target_times.isna().any() or (target_times < times).any():
                raise ValueError(
                    "Target timestamps must be present and on or after feature timestamps."
                )
            train_mask &= target_times < cutoff
        test_mask = times >= cutoff
        train = (
            frame.loc[train_mask].iloc[times[train_mask].argsort(kind="stable")].copy()
        )
        test = frame.loc[test_mask].iloc[times[test_mask].argsort(kind="stable")].copy()
        if train.empty or test.empty:
            raise ValueError(
                "The split must leave non-empty training and test periods."
            )
        return TrainTest(train, test)
