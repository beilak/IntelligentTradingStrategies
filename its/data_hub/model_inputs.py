"""Explicit input boundaries for models consuming stored OHLC changes."""

from collections.abc import Sequence

import numpy as np
import pandas as pd

OHLC_MODEL_FEATURES = (
    "open_pct_change_1d",
    "high_pct_change_1d",
    "low_pct_change_1d",
    "close_pct_change_1d",
)


def ohlc_model_inputs(
    frame: pd.DataFrame, columns: Sequence[str] = OHLC_MODEL_FEATURES
) -> pd.DataFrame:
    """Select price-change inputs; reject metadata and target column requests."""
    selected = list(columns)
    if not selected or len(set(selected)) != len(selected):
        raise ValueError("Provide non-empty, unique model feature names.")
    unexpected = set(selected) - set(OHLC_MODEL_FEATURES)
    if unexpected:
        raise ValueError(
            "Only OHLC percentage-change fields may be model inputs; "
            f"unsupported fields: {', '.join(sorted(unexpected))}."
        )
    inputs = frame.loc[:, selected].astype("float64")
    if inputs.columns.tolist() != selected:
        raise ValueError("Model input columns must be unique.")
    if not np.isfinite(inputs.to_numpy()).all():
        raise ValueError("Model inputs must be finite and non-null.")
    return inputs.copy()
