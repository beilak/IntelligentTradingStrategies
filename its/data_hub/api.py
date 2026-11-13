"""Data Hub discovery and stored-feature read routes."""

from __future__ import annotations

import asyncio
import json
from datetime import date, timedelta
from typing import Annotated

import pandas as pd
from fastapi import APIRouter, Depends, HTTPException, Query

from its.authz.context import AuthContext
from its.authz.dependencies import get_auth_context, require_permissions
from its.authz.errors import forbidden_error
from its.authz.permissions import Permissions
from its.data_hub.offline import (
    OfflineDataUnavailableError,
    offline_catalog,
    read_offline,
)
from its.data_hub.schema import DATASET_COLUMNS

router = APIRouter(prefix="/api/v1")


@router.get("/datasets")
def datasets(
    _auth: Annotated[
        AuthContext, Depends(require_permissions(Permissions.DATA_SOURCES_READ))
    ],
) -> dict[str, object]:
    """Discover the live adapters and registered offline table schemas."""
    live = [
        {
            "name": name,
            "source": "datahub",
            "time_column": columns[0],
            "entity_columns": ["figi", "ticker"],
            "features": columns[3:],
        }
        for name, columns in DATASET_COLUMNS.items()
    ]
    return {"items": live + offline_catalog()}


@router.get("/features/{dataset}")
async def stored_features(
    dataset: str,
    start_date: date,
    end_date: date,
    _auth: Annotated[AuthContext, Depends(get_auth_context)],
    features: Annotated[list[str] | None, Query()] = None,
    figis: Annotated[list[str] | None, Query()] = None,
    interval: str = "CANDLE_INTERVAL_DAY",
    is_complete: bool = True,
) -> dict[str, object]:
    """Read existing offline rows by event time; dates include both market days.

    This route does not perform Feast point-in-time joins, materialize features,
    or fetch missing data from the broker.
    """
    permission = {
        "prices": Permissions.DATA_PRICES_READ,
        "dividends": Permissions.DATA_DIVIDENDS_READ,
        "daily_ohlc_changes": Permissions.DATA_PRICES_READ,
        "hourly_ohlcv_lags": Permissions.DATA_PRICES_READ,
    }.get(dataset)
    if permission is None:
        raise HTTPException(status_code=404, detail="Unknown offline dataset.")
    if not _auth.has_permission(permission):
        raise forbidden_error(required_permissions=[permission])
    if start_date > end_date:
        raise HTTPException(
            status_code=422, detail="start_date must be on or before end_date."
        )
    if not figis or any(not figi.strip() for figi in figis):
        raise HTTPException(status_code=422, detail="Pass at least one non-empty figi.")
    try:
        start = pd.Timestamp(start_date, tz="Europe/Moscow").to_pydatetime()
        end = pd.Timestamp(
            end_date + timedelta(days=1), tz="Europe/Moscow"
        ).to_pydatetime()
        frame = await asyncio.to_thread(
            read_offline,
            dataset,
            start=start,
            end=end,
            features=features,
            figis=figis,
            interval=interval,
            is_complete=is_complete,
        )
    except OfflineDataUnavailableError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from None
    except (ValueError, OverflowError) as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from None
    # pandas serializes nullable Arrow values and aware timestamps consistently.
    return {
        "items": json.loads(frame.to_json(orient="records", date_format="iso")),
        "columns": list(frame.columns),
        "meta": {
            "source": "feast",
            "dataset": dataset,
            "time_column": "event_timestamp",
            "start_date": start_date.isoformat(),
            "end_date": end_date.isoformat(),
        },
    }
