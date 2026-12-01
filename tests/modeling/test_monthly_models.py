import sys
from types import SimpleNamespace
from unittest.mock import Mock

import numpy as np
import pandas as pd
import pytest

from its.modeling.monthly import (
    POLICY,
    completed_windows,
    prediction_window,
    training_rows,
    validate_version_tags,
)
from its.strategies import model_registry


def tags_for(date="2023-05", **updates):
    w = prediction_window(date)
    tags = {
        "training_policy": POLICY,
        "training_month": w.training_month,
        "prediction_month": w.prediction_month,
        "training_start": w.train_start.isoformat(),
        "available_from": w.available_from.isoformat(),
        "valid_until": w.valid_until.isoformat(),
        "min_candle_timestamp": w.train_start.isoformat(),
        "max_candle_timestamp": (
            w.available_from - pd.Timedelta(5, unit="D") - pd.Timedelta(1, unit="h")
        ).isoformat(),
        "min_feature_timestamp": (
            w.train_start + pd.Timedelta(1, unit="h")
        ).isoformat(),
        "max_feature_timestamp": (
            w.available_from - pd.Timedelta(5, unit="D")
        ).isoformat(),
        "max_target_timestamp": (
            w.available_from - pd.Timedelta(2, unit="D")
        ).isoformat(),
    }
    return {**tags, **updates}


def test_calendar_months_match_user_example_and_year_boundary():
    assert prediction_window("05.2023").training_month == "2023-04"
    assert prediction_window("2023-01-15").training_month == "2022-12"
    assert prediction_window("2023-04-30T21:30:00Z").prediction_month == "2023-05"
    windows = completed_windows("2020-01", "2026-11-13")
    assert len(windows) == 82
    assert windows[-1].training_month == "2026-10"
    assert windows[-1].prediction_month == "2026-11"


def test_training_uses_only_prior_month_and_purges_crossing_labels():
    times = pd.date_range("2023-03-25", "2023-05-05", freq="h", tz="Europe/Moscow")
    frame = pd.DataFrame(
        {
            "event_timestamp": times,
            "time": times - pd.Timedelta(1, unit="h"),
            "target_end": times + pd.Timedelta(3, unit="D"),
            "feature": np.arange(len(times)),
        }
    )
    w = prediction_window("2023-05")
    result = training_rows(frame, w)
    assert result.event_timestamp.min() == w.train_start + pd.Timedelta(1, unit="h")
    assert result.event_timestamp.max() == w.available_from - pd.Timedelta(73, unit="h")
    assert result.target_end.max() < w.available_from
    changed = frame.copy()
    changed.loc[changed.event_timestamp.ge(w.available_from), "feature"] = -1e10
    pd.testing.assert_frame_equal(result, training_rows(changed, w))


@pytest.mark.parametrize(
    "bad",
    [
        {"training_month": "2023-05"},
        {"prediction_month": "2023-06"},
        {"max_target_timestamp": "2023-05-01T00:00:00+03:00"},
        {"max_feature_timestamp": "2023-05-02"},
        {"min_feature_timestamp": "2020-01-01"},
        {"available_from": "2023-04-01"},
        {"training_start": "2023-03-01"},
    ],
)
def test_invalid_or_future_training_metadata_is_rejected(bad):
    with pytest.raises(ValueError):
        validate_version_tags(tags_for(**bad), "2023-05-15")


def setup_registry(monkeypatch, records):
    registry = Mock()
    registry.search_model_versions.return_value = records
    registry.get_model_version.side_effect = lambda name, version: next(
        r for r in records if r.version == version
    )
    monkeypatch.setitem(
        sys.modules, "mlflow", SimpleNamespace(MlflowClient=lambda: registry)
    )
    loaded = Mock()
    loaded.predict.return_value = np.zeros((1, 6))
    load = Mock(return_value=loaded)
    monkeypatch.setattr(model_registry, "load_registered_model", load)
    return registry, load


def record(version, month="2023-05", **tags):
    return SimpleNamespace(
        version=str(version), status="READY", tags=tags_for(month, **tags)
    )


def test_loader_selects_april_for_may_and_caches_by_month(monkeypatch):
    registry, load = setup_registry(monkeypatch, [record(40), record(82, "2026-11")])
    loader = model_registry.MonthlyModelLoader("trnfp-monthly")
    first = loader.load("2023-05-01")
    assert loader.load("2023-05-31") is first
    load.assert_called_once_with("trnfp-monthly", version="40")
    assert registry.search_model_versions.call_count == 1
    loader.load("2026-11-13")
    assert loader.resolved_versions == {"2023-05": "40", "2026-11": "82"}


def test_missing_month_never_uses_latest_model(monkeypatch):
    _, load = setup_registry(monkeypatch, [record(82, "2026-11")])
    with pytest.raises(LookupError, match="2023-04"):
        model_registry.MonthlyModelLoader("model").load("2023-05")
    load.assert_not_called()


def test_manifest_pins_version_even_if_newer_retraining_exists(monkeypatch):
    registry, load = setup_registry(monkeypatch, [record(40), record(90)])
    loader = model_registry.MonthlyModelLoader("model", versions={"2023-05": "40"})
    loader.load("2023-05")
    registry.search_model_versions.assert_not_called()
    load.assert_called_once_with("model", version="40")


def test_future_labels_block_loading_before_artifact_download(monkeypatch):
    _, load = setup_registry(
        monkeypatch, [record(40, max_target_timestamp="2023-05-02")]
    )
    with pytest.raises(ValueError, match="boundary"):
        model_registry.MonthlyModelLoader("model").load("2023-05")
    load.assert_not_called()


def test_model_catalog_is_frozen_for_backtest_lifetime(monkeypatch):
    records = [record(40)]
    registry, _load = setup_registry(monkeypatch, records)
    loader = model_registry.MonthlyModelLoader("model")
    loader.load("2023-05")
    records.append(record(90))
    loader.load("2023-05-20")
    assert loader.resolve_version("2023-05") == "40"
    assert registry.search_model_versions.call_count == 1


def test_batch_prediction_routes_each_month_and_preserves_input_order(monkeypatch):
    setup_registry(monkeypatch, [record(40), record(41, "2023-06")])

    def load(name, *, version):
        return SimpleNamespace(predict=lambda X: np.full((len(X), 6), int(version)))

    monkeypatch.setattr(model_registry, "load_registered_model", load)
    loader = model_registry.MonthlyModelLoader("model")
    features = pd.DataFrame({"price_feature": [1, 2, 3]})
    result = loader.predict_for_dates(
        features, ["2023-06-03", "2023-05-15", "2023-04-30T21:30Z"]
    )
    assert result[:, 0].tolist() == [41, 40, 40]
