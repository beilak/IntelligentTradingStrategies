"""Load a registered MLflow model for inference in a strategy."""

from __future__ import annotations

import re
from typing import TYPE_CHECKING, Any

from its.modeling.monthly import POLICY, prediction_window, validate_version_tags

if TYPE_CHECKING:
    from mlflow.pyfunc import PyFuncModel


def load_registered_model(
    name: str, *, version: int | str | None = None, alias: str | None = None
) -> PyFuncModel:
    """Load an explicit version or resolve an alias once, then call predict(frame).

    MLflow uses MLFLOW_TRACKING_URI and its configured registry. Keep the returned
    model for the duration of a strategy run so each prediction uses that version.
    """
    if not name.strip() or any(char in name for char in "/?#"):
        raise ValueError("Provide a registered model name without URI delimiters")
    if (version is None) == (alias is None):
        raise ValueError("Specify exactly one model version or alias")

    if alias is not None:
        if not re.fullmatch(r"[\w-]+", alias):
            raise ValueError("Model aliases may contain letters, digits, '_' and '-'")
        uri = f"models:/{name}@{alias}"
    else:
        if not re.fullmatch(r"[1-9][0-9]*", str(version)):
            raise ValueError("A model version must be a positive integer")
        uri = f"models:/{name}/{version}"

    try:
        from mlflow.pyfunc import load_model
    except ModuleNotFoundError as error:
        if error.name != "mlflow":
            raise
        raise ImportError(
            "Install services/strategy_backend/requirements-mlflow.txt "
            "to load a registered model"
        ) from error

    return load_model(uri)


class MonthlyModelLoader:
    """Resolve the prior month's model using the prediction origin's Moscow date.

    The registry catalog is captured on first use and fitted models are cached
    by version. Pass a manifest's ``versions`` mapping to pin an entire backtest.
    Missing months fail explicitly; no older/future model is substituted.
    """

    def __init__(
        self, name: str, *, versions: dict[str, str | int] | None = None
    ) -> None:
        if not name.strip() or any(char in name for char in "/?#'"):
            raise ValueError(
                "Provide a registered model name without URI/filter delimiters."
            )
        self.name = name
        self._pinned = dict(versions) if versions is not None else None
        self._catalog: list[Any] | None = None
        self._models: dict[str, Any] = {}
        self._resolved: dict[str, str] = {}
        self._client: Any = None

    def _registry(self):
        if self._client is None:
            try:
                from mlflow import MlflowClient
            except ModuleNotFoundError as error:
                raise ImportError(
                    "Install services/strategy_backend/requirements-mlflow.txt to load monthly models."
                ) from error
            self._client = MlflowClient()
        return self._client

    def resolve_version(self, as_of: object) -> str:
        window = prediction_window(as_of)
        month = window.prediction_month
        if month in self._resolved:
            return self._resolved[month]
        client = self._registry()
        if self._pinned is not None:
            selected = self._pinned.get(month)
        else:
            if self._catalog is None:
                self._catalog = []
                token = None
                while True:
                    page = client.search_model_versions(
                        f"name='{self.name}'", max_results=1000, page_token=token
                    )
                    self._catalog.extend(page)
                    token = getattr(page, "token", None)
                    if not token:
                        break
            candidates = [
                item
                for item in self._catalog
                if item.status == "READY"
                and item.tags.get("prediction_month") == month
                and item.tags.get("training_policy") == POLICY
            ]
            selected = max((int(item.version) for item in candidates), default=None)
        if selected is None:
            raise LookupError(
                f"No model trained for {window.training_month} to predict {month}: {self.name}."
            )
        if not re.fullmatch(r"[1-9][0-9]*", str(selected)):
            raise ValueError("Pinned model versions must be positive integers.")
        record = client.get_model_version(self.name, str(selected))
        if record.status != "READY":
            raise ValueError("The selected monthly model version is not ready.")
        validate_version_tags(record.tags, as_of)
        self._resolved[month] = str(selected)
        return str(selected)

    def load(self, as_of: object) -> Any:
        version = self.resolve_version(as_of)
        if version not in self._models:
            self._models[version] = load_registered_model(self.name, version=version)
        return self._models[version]

    def predict(self, features: Any, *, as_of: object) -> Any:
        """Predict one origin/month; pass only the model's declared feature columns."""
        return self.load(as_of).predict(features)

    def predict_for_dates(self, features: Any, timestamps: Any) -> Any:
        """Dispatch a historical batch by origin month and preserve row order.

        Keep timestamps separate from the estimator's input matrix. This also
        handles UTC observations that belong to a different Moscow month.
        """
        import numpy as np

        dates = list(timestamps)
        if len(features) != len(dates) or not dates:
            raise ValueError(
                "Provide one prediction timestamp for each non-empty feature row."
            )
        groups: dict[str, list[int]] = {}
        for position, date in enumerate(dates):
            month = prediction_window(date).prediction_month
            groups.setdefault(month, []).append(position)
        output = None
        for positions in groups.values():
            batch = np.asarray(
                self.predict(features.iloc[positions], as_of=dates[positions[0]])
            )
            if batch.shape[0] != len(positions):
                raise ValueError("Model output row count does not match its inputs.")
            if output is None:
                output = np.empty((len(features), *batch.shape[1:]), dtype=batch.dtype)
            elif output.shape[1:] != batch.shape[1:]:
                raise ValueError(
                    "Monthly model versions have inconsistent output shapes."
                )
            output[positions] = batch
        return output

    @property
    def resolved_versions(self) -> dict[str, str]:
        """Return prediction-month/version mappings already used in this backtest."""
        return dict(self._resolved)
