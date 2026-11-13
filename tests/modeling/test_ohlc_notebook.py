import json
from pathlib import Path
from unittest.mock import Mock

import numpy as np
import pandas as pd
import pytest

from its.data_hub import DataHub
from its.data_hub.model_inputs import ohlc_model_inputs

NOTEBOOK = (
    Path(__file__).resolve().parents[2] / "infra/jupyter/ohlc_next_day_return.ipynb"
)
FEATURES = [f"{name}_pct_change_1d" for name in ("open", "high", "low", "close")]


def execute_cell(cell_id, namespace):
    notebook = json.loads(NOTEBOOK.read_text())
    cell = next(cell for cell in notebook["cells"] if cell["id"] == cell_id)
    # Exercise the repository-owned notebook cells without MLflow dependencies.
    exec(  # noqa: S102
        compile("".join(cell["source"]), f"{NOTEBOOK}:{cell_id}", "exec"), namespace
    )


def stored_rows():
    times = pd.date_range("2024-01-01", periods=100, tz="UTC")
    return pd.DataFrame(
        {
            "figi": "A",
            "candle_interval": "CANDLE_INTERVAL_DAY",
            "time": times,
            "previous_time": times - pd.Timedelta(days=1),
            "event_timestamp": times + pd.Timedelta(days=1),
            **{
                name: np.arange(100, dtype=float) + index
                for index, name in enumerate(FEATURES)
            },
        }
    )


def test_target_uses_next_candle_without_shifting_current_features():
    stored = stored_rows()
    namespace = {"stored": stored}
    execute_cell("prepare", namespace)
    labeled = namespace["labeled"]
    assert len(labeled) == len(stored) - 1
    assert labeled.loc[0, "target"] == stored.loc[1, "close_pct_change_1d"]
    assert labeled.loc[0, "close_pct_change_1d"] == stored.loc[0, "close_pct_change_1d"]
    assert labeled.loc[0, "target_time"] == stored.loc[1, "event_timestamp"]
    assert (labeled["target_time"] > labeled["event_timestamp"]).all()


def test_missing_stored_row_does_not_create_a_longer_horizon_label():
    stored = stored_rows().drop(index=4).reset_index(drop=True)
    namespace = {"stored": stored}
    execute_cell("prepare", namespace)
    labeled = namespace["labeled"]
    assert pd.Timestamp("2024-01-04", tz="UTC") not in set(labeled["time"])
    assert pd.Timestamp("2024-01-03", tz="UTC") in set(labeled["time"])


def test_split_purges_targets_crossing_the_test_boundary():
    namespace = {
        "stored": stored_rows(),
        "DataHub": DataHub,
        "ohlc_model_inputs": ohlc_model_inputs,
        "pd": pd,
        "feature_names": FEATURES,
        "test_start_date": "2024-03-15",
    }
    execute_cell("prepare", namespace)
    execute_cell("split", namespace)
    train, test = namespace["train"], namespace["test"]
    cutoff = pd.Timestamp("2024-03-15", tz="Europe/Moscow").tz_convert("UTC")
    assert train["target_time"].max() < cutoff <= test["event_timestamp"].min()
    assert len(namespace["labeled"]) == len(train) + len(test) + 1
    assert namespace["X_train"].columns.tolist() == FEATURES


def forecast_inputs():
    prices = pd.DataFrame(
        {
            "figi": ["A", "A"],
            "time": pd.to_datetime(["2026-11-11T21:00:00Z", "2026-11-12T21:00:00Z"]),
            "close": [100.0, 110.0],
            "is_complete": [True, True],
        }
    )
    features = pd.DataFrame(
        {
            "figi": ["A", "A"],
            "time": prices["time"],
            "event_timestamp": prices["time"] + pd.Timedelta(days=1),
            **{name: [1.0, 2.0] for name in FEATURES},
        }
    )
    namespace = {"np": np, "pd": pd, "ohlc_model_inputs": ohlc_model_inputs}
    execute_cell("latest-price-function", namespace)
    return namespace["make_price_forecast"], prices, features


@pytest.mark.parametrize(
    ("percent", "expected"), [(5.0, 105.0), (-2.0, 98.0), (0.0, 100.0)]
)
def test_next_price_uses_percent_units_and_excludes_future_features(percent, expected):
    function, prices, features = forecast_inputs()
    model = Mock()
    model.predict.return_value = np.array([percent])
    result = function(
        model,
        prices,
        features,
        FEATURES,
        figi="A",
        as_of=pd.Timestamp("2026-11-13T12:00:00Z"),
        model_uri="models:/model/3",
    )
    assert result["last_close"].iloc[0] == 100.0
    assert result["predicted_next_close"].iloc[0] == expected
    assert result["model_uri"].iloc[0] == "models:/model/3"
    assert model.predict.call_args.args[0][FEATURES[0]].tolist() == [1.0]


def test_latest_forecast_rejects_stale_features():
    function, prices, features = forecast_inputs()
    with pytest.raises(ValueError, match="stale"):
        function(
            Mock(),
            prices,
            features.iloc[:1],
            FEATURES,
            figi="A",
            as_of=pd.Timestamp("2026-11-14T12:00:00Z"),
            model_uri="models:/model/3",
        )


@pytest.mark.parametrize("percent", [np.nan, np.inf, -100.0, -120.0])
def test_latest_forecast_rejects_invalid_price_predictions(percent):
    function, prices, features = forecast_inputs()
    model = Mock()
    model.predict.return_value = [percent]
    with pytest.raises(ValueError, match="finite"):
        function(
            model,
            prices,
            features,
            FEATURES,
            figi="A",
            as_of=pd.Timestamp("2026-11-13T12:00:00Z"),
            model_uri="models:/model/3",
        )


def test_metadata_changes_do_not_change_model_inputs():
    frame = stored_rows().assign(target=999.0, target_time="2099-01-01")
    original = ohlc_model_inputs(frame)
    changed = frame.assign(
        time=pd.Timestamp("2099-01-01", tz="UTC"),
        previous_time=pd.Timestamp("1900-01-01", tz="UTC"),
        event_timestamp=123456789,
        target=1e10,
        target_time="1900-01-01",
    )
    pd.testing.assert_frame_equal(original, ohlc_model_inputs(changed))
    assert original.columns.tolist() == FEATURES


@pytest.mark.parametrize(
    "field",
    ["time", "previous_time", "event_timestamp", "target_time", "target", "figi"],
)
def test_metadata_cannot_be_requested_as_model_features(field):
    with pytest.raises(ValueError, match="Only OHLC"):
        ohlc_model_inputs(stored_rows(), [*FEATURES, field])


def test_inference_rejects_time_fields_before_calling_the_model():
    function, prices, features = forecast_inputs()
    model = Mock()
    with pytest.raises(ValueError, match="Only OHLC"):
        function(
            model,
            prices,
            features,
            [*FEATURES, "time"],
            figi="A",
            as_of=pd.Timestamp("2026-11-13T12:00:00Z"),
            model_uri="models:/model/3",
        )
    model.predict.assert_not_called()
