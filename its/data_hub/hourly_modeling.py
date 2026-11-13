"""Hourly-model input selection and elapsed-time future range targets."""

import numpy as np
import pandas as pd

from its.data_hub.schema import HOURLY_OHLCV_FEATURES

HORIZONS = (1, 2, 3)
RANGE_TARGETS = tuple(
    f"target_{edge}_{days}d" for days in HORIZONS for edge in ("low", "high")
)


def hourly_model_inputs(frame: pd.DataFrame) -> pd.DataFrame:
    """Permit 35 percentage changes and the two explicitly requested markers."""
    result = frame.loc[:, list(HOURLY_OHLCV_FEATURES)].astype("float64").copy()
    if (
        result.columns.tolist() != list(HOURLY_OHLCV_FEATURES)
        or np.isinf(result.to_numpy()).any()
    ):
        raise ValueError("Invalid hourly model feature matrix.")
    if not result.weekday.between(1, 7).all() or not result.hour.between(0, 23).all():
        raise ValueError("Invalid Moscow weekday/hour markers.")
    # Undefined changes from zero volume remain NaN for train-only imputation.
    price_features = [name for name in HOURLY_OHLCV_FEATURES if "volume" not in name]
    if result[price_features].isna().any().any():
        raise ValueError("Price changes and calendar markers must be present.")
    return result


def build_range_targets(rows: pd.DataFrame) -> pd.DataFrame:
    """Label future hourly low/high extrema in (t, t+24/48/72h], in percent.

    A horizon is labeled only after its complete elapsed window has passed and
    contains at least one future candle. Metadata target_end is the 72-hour
    cutoff, used to purge all training labels crossing a validation/test split.
    """
    outputs = []
    for _, group in rows.groupby("figi", sort=False):
        group = group.sort_values("event_timestamp").copy().reset_index(drop=True)
        if group.event_timestamp.duplicated().any():
            raise ValueError("Duplicate feature timestamps.")
        events = pd.DatetimeIndex(group.event_timestamp)
        if events.tz is None:
            raise ValueError("Feature timestamps must be timezone-aware.")
        lows, highs, closes = (
            group[name].to_numpy(dtype=float) for name in ("low", "high", "close")
        )
        if (
            not np.isfinite(np.column_stack([lows, highs, closes])).all()
            or (closes <= 0).any()
        ):
            raise ValueError("Target source prices must be finite and closes positive.")
        for days in HORIZONS:
            cutoffs = events + pd.Timedelta(days, unit="D")
            ends = events.searchsorted(cutoffs, side="right")
            target_low, target_high = np.full(len(group), np.nan), np.full(
                len(group), np.nan
            )
            baseline_low, baseline_high = np.full(len(group), np.nan), np.full(
                len(group), np.nan
            )
            starts = events.searchsorted(
                events - pd.Timedelta(days, unit="D"), side="right"
            )
            for i, end in enumerate(ends):
                if cutoffs[i] <= events[-1] and end > i + 1:
                    target_low[i] = (lows[i + 1 : end].min() / closes[i] - 1) * 100
                    target_high[i] = (highs[i + 1 : end].max() / closes[i] - 1) * 100
                baseline_low[i] = (lows[starts[i] : i + 1].min() / closes[i] - 1) * 100
                baseline_high[i] = (
                    highs[starts[i] : i + 1].max() / closes[i] - 1
                ) * 100
            group[f"target_low_{days}d"] = target_low
            group[f"target_high_{days}d"] = target_high
            group[f"past_low_{days}d"] = baseline_low
            group[f"past_high_{days}d"] = baseline_high
        group["target_end"] = events + pd.Timedelta(3, unit="D")
        outputs.append(group)
    return pd.concat(outputs, ignore_index=True).sort_values(
        ["event_timestamp", "figi"], ignore_index=True
    )


def evaluate_ranges(actual: pd.DataFrame, predicted: np.ndarray) -> pd.DataFrame:
    """Report low/high errors and whole-window containment, without CI claims."""
    if predicted.shape != (len(actual), len(RANGE_TARGETS)):
        raise ValueError("Expected six predictions per hourly observation.")
    metrics = []
    base = actual.close.to_numpy()
    for i, days in enumerate(HORIZONS):
        truth = actual[[f"target_low_{days}d", f"target_high_{days}d"]].to_numpy()
        forecast = predicted[:, 2 * i : 2 * i + 2]
        if not np.isfinite(forecast).all() or (forecast[:, 0] > forecast[:, 1]).any():
            raise ValueError("Predicted low/high ranges must be finite and ordered.")
        errors = np.abs(forecast - truth)
        metrics.append(
            {
                "horizon_days": days,
                "low_mae_pct_points": errors[:, 0].mean(),
                "high_mae_pct_points": errors[:, 1].mean(),
                "mean_mae_rub": (errors * base[:, None] / 100).mean(),
                "whole_window_coverage": (
                    (forecast[:, 0] <= truth[:, 0]) & (forecast[:, 1] >= truth[:, 1])
                ).mean(),
            }
        )
    return pd.DataFrame(metrics).set_index("horizon_days")
