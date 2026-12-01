"""Calendar-month training policy with a strict label-availability cutoff."""

from __future__ import annotations

import re
from dataclasses import dataclass

import pandas as pd

POLICY = "previous_calendar_month_only"
TIME_ZONE = "Europe/Moscow"


def market_timestamp(value: object) -> pd.Timestamp:
    if isinstance(value, str) and re.fullmatch(r"\d{2}\.\d{4}", value):
        month, year = value.split(".")
        value = f"{year}-{month}-01"
    timestamp = pd.Timestamp(value)
    if pd.isna(timestamp):
        raise ValueError("Provide a valid model selection timestamp.")
    return (
        timestamp.tz_localize(TIME_ZONE)
        if timestamp.tzinfo is None
        else timestamp.tz_convert(TIME_ZONE)
    )


def month_start(value: object) -> pd.Timestamp:
    timestamp = market_timestamp(value)
    return timestamp.normalize().replace(day=1)


@dataclass(frozen=True)
class MonthlyWindow:
    train_start: pd.Timestamp
    available_from: pd.Timestamp
    valid_until: pd.Timestamp

    @property
    def training_month(self) -> str:
        return self.train_start.strftime("%Y-%m")

    @property
    def prediction_month(self) -> str:
        return self.available_from.strftime("%Y-%m")


def prediction_window(as_of: object) -> MonthlyWindow:
    start = month_start(as_of)
    return MonthlyWindow(
        start - pd.offsets.MonthBegin(1), start, start + pd.offsets.MonthBegin(1)
    )


def completed_windows(first_training_month: str, as_of: object) -> list[MonthlyWindow]:
    cursor = month_start(first_training_month)
    last_boundary = month_start(as_of)
    windows = []
    while cursor < last_boundary:
        available = cursor + pd.offsets.MonthBegin(1)
        windows.append(
            MonthlyWindow(cursor, available, available + pd.offsets.MonthBegin(1))
        )
        cursor = available
    return windows


def training_rows(frame: pd.DataFrame, window: MonthlyWindow) -> pd.DataFrame:
    events = pd.to_datetime(frame["event_timestamp"], utc=True)
    labels = pd.to_datetime(frame["target_end"], utc=True)
    candles = pd.to_datetime(frame["time"], utc=True)
    if events.isna().any() or labels.isna().any() or not labels.gt(events).all():
        raise ValueError("Expected present, future label-availability timestamps.")
    return (
        frame.loc[
            events.ge(window.train_start)
            & events.lt(window.available_from)
            & candles.ge(window.train_start)
            & candles.lt(window.available_from)
            & labels.lt(window.available_from)
        ]
        .sort_values("event_timestamp")
        .copy()
    )


def validate_version_tags(tags: dict[str, str], as_of: object) -> None:
    """Reject a registry record whose declared training window permits leakage."""
    window = prediction_window(as_of)
    expected = {
        "training_policy": POLICY,
        "training_month": window.training_month,
        "prediction_month": window.prediction_month,
    }
    if any(tags.get(name) != value for name, value in expected.items()):
        raise ValueError(
            "Model does not match the previous-calendar-month training policy."
        )
    for name, expected_time in (
        ("training_start", window.train_start),
        ("available_from", window.available_from),
        ("valid_until", window.valid_until),
    ):
        if name not in tags or market_timestamp(tags[name]) != expected_time:
            raise ValueError(f"Invalid monthly model boundary: {name}.")
    if not window.available_from <= market_timestamp(as_of) < window.valid_until:
        raise ValueError("Model is not valid for this prediction timestamp.")
    try:
        first = market_timestamp(tags["min_feature_timestamp"])
        last = market_timestamp(tags["max_feature_timestamp"])
        label_end = market_timestamp(tags["max_target_timestamp"])
        first_candle = market_timestamp(tags["min_candle_timestamp"])
        last_candle = market_timestamp(tags["max_candle_timestamp"])
    except KeyError as error:
        raise ValueError(
            "Model is missing training-availability audit metadata."
        ) from error
    if not window.train_start <= first <= last < label_end < window.available_from:
        raise ValueError(
            "Model training data or labels cross the allowed calendar-month boundary."
        )
    if not window.train_start <= first_candle <= last_candle < window.available_from:
        raise ValueError("Training candles cross the allowed calendar-month boundary.")
