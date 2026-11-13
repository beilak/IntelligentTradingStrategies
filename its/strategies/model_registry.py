"""Load a registered MLflow model for inference in a strategy."""

from __future__ import annotations

import re
from typing import TYPE_CHECKING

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
