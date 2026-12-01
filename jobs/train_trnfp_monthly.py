"""Train one TRNFP hourly model per complete month and publish a registry series."""

from __future__ import annotations

import argparse
import hashlib
import json
from importlib.metadata import version
from pathlib import Path

import numpy as np
import pandas as pd
from sklearn.ensemble import RandomForestRegressor
from sklearn.impute import SimpleImputer
from sklearn.pipeline import Pipeline

from its.data_hub import DataHub
from its.data_hub.hourly_modeling import (
    RANGE_TARGETS,
    build_range_targets,
    evaluate_ranges,
    hourly_model_inputs,
)
from its.data_hub.schema import HOURLY_OHLCV_FEATURES
from its.modeling.monthly import (
    POLICY,
    completed_windows,
    market_timestamp,
    training_rows,
    validate_version_tags,
)

DEFAULT_MODEL_NAME = "its-trnfp-hourly-price-windows-monthly"
PARAMETERS = {
    "n_estimators": 100,
    "max_depth": 6,
    "min_samples_leaf": 10,
    "random_state": 42,
    "n_jobs": 2,
}


def load_dataset(
    hub: DataHub, first_month: str, as_of: object, figi: str
) -> pd.DataFrame:
    end = market_timestamp(as_of)
    start = market_timestamp(first_month).normalize().replace(day=1)
    features = hub.load(
        "hourly_ohlcv_lags",
        source="feast",
        figis=figi,
        start=start.date(),
        end=end.date(),
        interval="CANDLE_INTERVAL_HOUR",
    )
    raw = hub.load(
        "prices",
        source="feast",
        figis=figi,
        start=(start - pd.Timedelta(30, unit="D")).date(),
        end=end.date(),
        interval="CANDLE_INTERVAL_HOUR",
        features=["open", "high", "low", "close", "volume", "is_complete"],
    )
    raw = raw.loc[raw.event_timestamp.le(end) & raw.is_complete.eq(True)].copy()
    features = features.loc[features.event_timestamp.le(end)].copy()
    if raw.empty or features.empty:
        raise ValueError(
            "No hourly source/features. Run jobs.load_hourly_ohlcv_lags first."
        )
    targets = build_range_targets(raw)
    keys = ["figi", "time", "event_timestamp", "candle_interval"]
    frame = features.merge(
        targets[[*keys, "close", "target_end", *RANGE_TARGETS]],
        on=keys,
        validate="one_to_one",
    )
    return (
        frame.dropna(subset=list(RANGE_TARGETS))
        .sort_values("event_timestamp")
        .reset_index(drop=True)
    )


def run(
    *,
    first_month: str,
    as_of: object,
    output_dir: Path,
    figi: str = "BBG00475KHX6",
    model_name: str = DEFAULT_MODEL_NAME,
    min_rows: int = 10,
) -> dict:
    import mlflow
    import mlflow.sklearn
    from mlflow.models import infer_signature

    if not model_name or any(c in model_name for c in "/?#'"):
        raise ValueError("Invalid registered model name.")
    output_dir.mkdir(parents=True, exist_ok=True)
    as_of = market_timestamp(as_of)
    windows = completed_windows(first_month, as_of)
    if not windows:
        raise ValueError("No completed training months in the requested range.")
    with DataHub(timeout=600) as hub:
        dataset = load_dataset(hub, first_month, as_of, figi)
    # Validate every planned training month before publishing any versions.
    for window in windows:
        if len(training_rows(dataset, window)) < min_rows:
            raise ValueError(
                f"Insufficient training observations for {window.training_month}; no fallback model is permitted."
            )
    client = mlflow.MlflowClient()
    catalog = []
    token = None
    while True:
        page = client.search_model_versions(
            f"name='{model_name}'", max_results=1000, page_token=token
        )
        catalog.extend(page)
        token = getattr(page, "token", None)
        if not token:
            break
    mlflow.set_experiment("TRNFP monthly previous-month models")
    manifest = {
        "model_name": model_name,
        "training_policy": POLICY,
        "as_of": as_of.isoformat(),
        "figi": figi,
        "versions": {},
        "months": [],
        "complete": False,
    }
    all_predictions = []
    for window in windows:
        train = training_rows(dataset, window)
        test = dataset.loc[
            dataset.event_timestamp.ge(window.available_from)
            & dataset.event_timestamp.lt(window.valid_until)
        ].copy()
        X, y = hourly_model_inputs(train), train[list(RANGE_TARGETS)]
        snapshot = train[
            [
                "figi",
                "event_timestamp",
                "target_end",
                "close",
                *HOURLY_OHLCV_FEATURES,
                *RANGE_TARGETS,
            ]
        ].to_csv(index=False)
        digest = hashlib.sha256(
            (snapshot + json.dumps(PARAMETERS, sort_keys=True) + POLICY).encode()
        ).hexdigest()
        tags = {
            "training_policy": POLICY,
            "training_month": window.training_month,
            "prediction_month": window.prediction_month,
            "training_start": window.train_start.isoformat(),
            "available_from": window.available_from.isoformat(),
            "valid_until": window.valid_until.isoformat(),
            "min_feature_timestamp": train.event_timestamp.min().isoformat(),
            "min_candle_timestamp": train.time.min().isoformat(),
            "max_candle_timestamp": train.time.max().isoformat(),
            "max_feature_timestamp": train.event_timestamp.max().isoformat(),
            "max_target_timestamp": train.target_end.max().isoformat(),
            "training_fingerprint": digest,
            "figi": figi,
            "ticker": "TRNFP",
            "interval": "CANDLE_INTERVAL_HOUR",
            "low_sample_month": str(len(train) < 100).lower(),
            "purpose": "historical_replay",
        }
        validate_version_tags(tags, window.available_from)
        previous = [
            item
            for item in catalog
            if item.status == "READY"
            and item.tags.get("training_fingerprint") == digest
            and item.tags.get("prediction_month") == window.prediction_month
            and item.tags.get("training_policy") == POLICY
            and client.get_run(item.run_id).info.status == "FINISHED"
        ]
        if previous:
            registered = max(previous, key=lambda item: int(item.version))
            validate_version_tags(registered.tags, window.available_from)
            model = mlflow.pyfunc.load_model(
                f"models:/{model_name}/{registered.version}"
            )
            run_id = registered.run_id
            reused = True
        else:
            model = Pipeline(
                [
                    (
                        "imputer",
                        SimpleImputer(strategy="median", keep_empty_features=True),
                    ),
                    ("forest", RandomForestRegressor(**PARAMETERS)),
                ]
            )
            model.fit(X, y)
            with mlflow.start_run(
                run_name=f"train-{window.training_month}-predict-{window.prediction_month}"
            ) as tracking_run:
                mlflow.set_tags(tags)
                mlflow.log_params(
                    {
                        "train_rows": len(train),
                        "test_rows": len(test),
                        "feature_count": len(HOURLY_OHLCV_FEATURES),
                        "training_month": window.training_month,
                        "prediction_month": window.prediction_month,
                        "max_target_timestamp": tags["max_target_timestamp"],
                        "fixed_settings": True,
                        **PARAMETERS,
                    }
                )
                mlflow.log_text(snapshot, "data/training_snapshot.csv")
                mlflow.log_dict(
                    {
                        "features": list(HOURLY_OHLCV_FEATURES),
                        "outputs": list(RANGE_TARGETS),
                        "training_policy": POLICY,
                        "horizon_hours": [24, 48, 72],
                        "target_units": "percent of origin close",
                    },
                    "model_contract.json",
                )
                if not test.empty:
                    predicted = model.predict(hourly_model_inputs(test))
                    metrics = evaluate_ranges(test, predicted)
                    baseline = np.tile(y.mean().to_numpy(), (len(test), 1))
                    baseline_metrics = evaluate_ranges(test, baseline)
                    for estimator, values in (
                        ("model", metrics),
                        ("training_mean", baseline_metrics),
                    ):
                        for horizon, row in values.iterrows():
                            mlflow.log_metrics(
                                {
                                    f"{estimator}_{horizon}d_{key}": float(value)
                                    for key, value in row.items()
                                }
                            )
                    mlflow.log_text(
                        metrics.to_csv(), "evaluation/next_month_metrics.csv"
                    )
                example = X.iloc[:3]
                logged = mlflow.sklearn.log_model(
                    model,
                    name="trnfp_monthly_ranges",
                    signature=infer_signature(example, model.predict(example)),
                    input_example=example,
                    serialization_format="skops",
                    skops_trusted_types=["sklearn.tree._tree.Tree", "numpy.dtype"],
                    pip_requirements=[
                        f"{p}=={version(p)}"
                        for p in ["mlflow", "scikit-learn", "skops", "numpy", "pandas"]
                    ],
                )
                registered = mlflow.register_model(
                    logged.model_uri, model_name, tags=tags
                )
                restored = mlflow.pyfunc.load_model(
                    f"models:/{model_name}/{registered.version}"
                )
                np.testing.assert_allclose(
                    restored.predict(example), model.predict(example)
                )
                if not test.empty:
                    exported = test[
                        [
                            "figi",
                            "event_timestamp",
                            "target_end",
                            "close",
                            *RANGE_TARGETS,
                        ]
                    ].copy()
                    for i, target in enumerate(RANGE_TARGETS):
                        exported[target.replace("target_", "predicted_")] = predicted[
                            :, i
                        ]
                    mlflow.log_text(
                        exported.to_csv(index=False),
                        "evaluation/next_month_predictions.csv",
                    )
                run_id = tracking_run.info.run_id
            reused = False
        if not test.empty:
            predicted = np.asarray(model.predict(hourly_model_inputs(test)))
            export = test[
                ["figi", "event_timestamp", "target_end", "close", *RANGE_TARGETS]
            ].copy()
            export["training_month"] = window.training_month
            export["model_version"] = str(registered.version)
            for i, target in enumerate(RANGE_TARGETS):
                export[target.replace("target_", "predicted_")] = predicted[:, i]
            all_predictions.append(export)
        record = {
            "training_month": window.training_month,
            "prediction_month": window.prediction_month,
            "version": str(registered.version),
            "run_id": run_id,
            "train_rows": len(train),
            "test_rows": len(test),
            "low_sample_month": len(train) < 100,
            "reused": reused,
            "training_fingerprint": digest,
            "max_target_timestamp": tags["max_target_timestamp"],
            "available_from": tags["available_from"],
        }
        manifest["versions"][window.prediction_month] = str(registered.version)
        manifest["months"].append(record)
        _save_manifest(output_dir, manifest)
        print(json.dumps(record), flush=True)
    manifest["complete"] = True
    _save_manifest(output_dir, manifest)
    if all_predictions:
        combined = pd.concat(all_predictions, ignore_index=True)
        combined.to_csv(output_dir / "monthly_predictions.csv", index=False)
        forecast = combined[
            [target.replace("target_", "predicted_") for target in RANGE_TARGETS]
        ].to_numpy()
        evaluate_ranges(combined, forecast).to_csv(output_dir / "aggregate_metrics.csv")
    pd.DataFrame(manifest["months"]).to_csv(
        output_dir / "monthly_summary.csv", index=False
    )
    return manifest


def _save_manifest(directory: Path, manifest: dict) -> None:
    staging = directory / ".monthly_manifest.tmp"
    staging.write_text(json.dumps(manifest, indent=2) + "\n")
    staging.replace(directory / "monthly_manifest.json")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--first-month", default="2020-01")
    parser.add_argument(
        "--as-of",
        help="Dataset availability cutoff, Moscow time if no timezone is supplied",
    )
    parser.add_argument("--model-name", default=DEFAULT_MODEL_NAME)
    parser.add_argument("--output-dir", type=Path, default=Path("monthly_trnfp"))
    args = parser.parse_args()
    run(
        first_month=args.first_month,
        as_of=args.as_of or pd.Timestamp.now(tz="Europe/Moscow"),
        model_name=args.model_name,
        output_dir=args.output_dir,
    )


if __name__ == "__main__":
    main()
