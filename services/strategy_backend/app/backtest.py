from __future__ import annotations

import asyncio
import json
import os
from datetime import date
from pathlib import Path
from typing import Annotated, Any

import httpx
import pandas as pd
from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Request, status
from pandas.tseries.frequencies import to_offset
from pydantic import BaseModel, Field, field_validator

from its.authz.context import AuthContext
from its.authz.dependencies import require_permissions
from its.authz.permissions import Permissions
from its.strategies.testing.backtest import (
    cache_path,
    enrich_backtest_payload_with_stocks,
    generate_backtest_report,
    list_test_paths,
    read_json,
    read_test_summary,
)
from its.strategies.testing.backtest.core import load_registered_trading_strategy
from its.strategies.testing.cpcv import load_registered_model
from services.strategy_backend.app.test_runs import (
    TEST_RUNS,
    execute_test_run,
    find_test_run,
    list_test_runs,
    prune_test_runs,
    public_test_run,
    queue_test_run,
)

DATA_BACKEND_BASE_URL = os.getenv(
    "DATA_BACKEND_BASE_URL",
    "http://data-backend:8000/api/v1",
).rstrip("/")

router = APIRouter(prefix="/models/{model_name}/backtest", tags=["backtest"])
BACKTEST_RUNS = TEST_RUNS


class BacktestRunRequest(BaseModel):
    test_name: str = Field(min_length=1, max_length=80)
    start_date: date
    end_date: date
    interval: str = "CANDLE_INTERVAL_DAY"
    class_code: str = "TQBR"
    trading_start_date: date | None = None
    rebalance_freq: Annotated[int, Field(gt=0, strict=True)] | str = "3ME"
    rebalance_on: str = "last"
    init_cash: float = Field(default=1_000_000.0, gt=0)
    fees: float = Field(default=0.0008, ge=0)
    slippage: float = Field(default=0.0, ge=0)
    freq: str | None = None
    rolling_window: int = Field(default=252, ge=2, le=2000)
    tax_rate: float = Field(default=0.13, ge=0, le=1)

    @field_validator("rebalance_freq")
    @classmethod
    def validate_rebalance_freq(cls, value: int | str) -> int | str:
        if isinstance(value, str):
            try:
                valid = to_offset(value).n > 0
            except ValueError:
                valid = False
            if not valid:
                raise ValueError("Use a positive candle count or time offset.")
        return value


@router.get("/tests")
async def list_backtest_tests(
    model_name: str,
    _auth: AuthContext = Depends(require_permissions(Permissions.STRATEGY_TEST_READ)),
) -> dict[str, Any]:
    return {"items": [read_test_summary(path) for path in list_test_paths(model_name)]}


@router.get("/tests/{test_name}")
async def get_backtest_test(
    model_name: str,
    test_name: str,
    http_request: Request,
    _auth: AuthContext = Depends(
        require_permissions(
            Permissions.STRATEGY_TEST_READ,
            Permissions.DATA_INSTRUMENTS_READ,
        )
    ),
) -> dict[str, Any]:
    path = cache_path(model_name, test_name)
    if not path.exists():
        raise HTTPException(status_code=404, detail="Backtest cache was not found.")
    return await enrich_cached_backtest(
        read_json(path), authorization=http_request.headers.get("authorization")
    )


@router.post("/run")
async def run_backtest_test(
    model_name: str,
    request: BacktestRunRequest,
    http_request: Request,
    _auth: AuthContext = Depends(
        require_permissions(
            Permissions.STRATEGY_TEST_RUN,
            Permissions.DATA_INSTRUMENTS_READ,
            Permissions.DATA_PRICES_READ,
            Permissions.DATA_DIVIDENDS_READ,
        )
    ),
) -> dict[str, Any]:
    request, tickers = prepare_model_backtest(model_name, request)
    return await run_backtest_flow(
        subject_name=model_name,
        request=request,
        output_path=cache_path(model_name, request.test_name),
        report_factory=generate_backtest_report,
        authorization=http_request.headers.get("authorization"),
        tickers=tickers,
    )


@router.post("/runs", status_code=status.HTTP_202_ACCEPTED)
async def start_backtest_run(
    model_name: str,
    request: BacktestRunRequest,
    background_tasks: BackgroundTasks,
    http_request: Request,
    _auth: AuthContext = Depends(
        require_permissions(
            Permissions.STRATEGY_TEST_RUN,
            Permissions.DATA_INSTRUMENTS_READ,
            Permissions.DATA_PRICES_READ,
            Permissions.DATA_DIVIDENDS_READ,
        )
    ),
) -> dict[str, Any]:
    request, tickers = prepare_model_backtest(model_name, request)
    return public_test_run(
        queue_backtest_run(
            subject_name=model_name,
            request=request,
            output_path=cache_path(model_name, request.test_name),
            report_factory=generate_backtest_report,
            authorization=http_request.headers.get("authorization"),
            background_tasks=background_tasks,
            tickers=tickers,
        )
    )


@router.get("/runs")
async def list_backtest_runs(
    model_name: str,
    _auth: AuthContext = Depends(require_permissions(Permissions.STRATEGY_TEST_READ)),
) -> dict[str, Any]:
    return {
        "items": [
            public_test_run(run)
            for run in list_test_runs(test_type="backtest", subject_name=model_name)
        ]
    }


@router.get("/runs/{run_id}")
async def get_backtest_run(
    model_name: str,
    run_id: str,
    _auth: AuthContext = Depends(require_permissions(Permissions.STRATEGY_TEST_READ)),
) -> dict[str, Any]:
    run = find_test_run(run_id, test_type="backtest", subject_name=model_name)
    if run is None:
        raise HTTPException(status_code=404, detail="Backtest run was not found.")
    return public_test_run(run)


def queue_backtest_run(
    *,
    subject_name: str,
    request: BacktestRunRequest,
    output_path: Path,
    report_factory: Any,
    authorization: str | None,
    background_tasks: BackgroundTasks,
    tickers: tuple[str, ...] = (),
) -> dict[str, Any]:
    validate_backtest_request(request)
    return queue_test_run(
        test_type="backtest",
        subject_name=subject_name,
        test_name=request.test_name,
        output_path=output_path,
        flow=run_backtest_flow,
        flow_kwargs={
            "subject_name": subject_name,
            "request": request,
            "output_path": output_path,
            "report_factory": report_factory,
            "authorization": authorization,
            "tickers": tickers,
        },
        background_tasks=background_tasks,
    )


async def execute_backtest_run(**kwargs: Any) -> None:
    run_id = str(kwargs.pop("run_id"))
    await execute_test_run(
        run_id=run_id,
        flow=run_backtest_flow,
        flow_kwargs=kwargs,
    )


def prune_backtest_runs() -> None:
    prune_test_runs()


def validate_backtest_request(request: BacktestRunRequest) -> None:
    if request.start_date >= request.end_date:
        raise HTTPException(
            status_code=422, detail="start_date must be before end_date."
        )
    if request.trading_start_date and request.trading_start_date < request.start_date:
        raise HTTPException(
            status_code=422,
            detail="trading_start_date must be inside the loaded date range.",
        )


def prepare_model_backtest(
    model_name: str, request: BacktestRunRequest
) -> tuple[BacktestRunRequest, tuple[str, ...]]:
    return _prepare_backtest_request(
        model_name, request, load_registered_model(model_name)
    )


def prepare_trading_strategy_backtest(
    strategy_name: str, request: BacktestRunRequest
) -> tuple[BacktestRunRequest, tuple[str, ...]]:
    return _prepare_backtest_request(
        strategy_name, request, load_registered_trading_strategy(strategy_name)
    )


def _prepare_backtest_request(
    name: str, request: BacktestRunRequest, builder: type[Any]
) -> tuple[BacktestRunRequest, tuple[str, ...]]:
    defaults = getattr(builder, "BACKTEST_DEFAULTS", {})
    request = request.model_copy(
        update={
            key: value
            for key, value in defaults.items()
            if key not in request.model_fields_set
        }
    )
    required_interval = getattr(builder, "REQUIRED_CANDLE_INTERVAL", None)
    if required_interval and request.interval != required_interval:
        raise HTTPException(
            status_code=422,
            detail=f"{name} requires candle interval {required_interval}.",
        )
    required_class_code = getattr(builder, "REQUIRED_CLASS_CODE", None)
    if required_class_code and request.class_code.upper() != required_class_code:
        raise HTTPException(
            status_code=422,
            detail=f"{name} requires class code {required_class_code}.",
        )
    return request, getattr(builder, "BACKTEST_TICKERS", ())


async def run_backtest_flow(
    *,
    subject_name: str,
    request: BacktestRunRequest,
    output_path: Path,
    report_factory: Any,
    authorization: str | None,
    tickers: tuple[str, ...] = (),
) -> dict[str, Any]:
    validate_backtest_request(request)

    stocks = await fetch_stocks(request, authorization=authorization, tickers=tickers)
    figis = [item["figi"] for item in stocks if item.get("figi")]
    if not figis:
        raise HTTPException(status_code=404, detail="No assets found for Backtesting.")

    prices = await fetch_prices(figis, request, authorization=authorization)
    if prices.empty:
        raise HTTPException(status_code=404, detail="No prices found for Backtesting.")
    dividends_info = await fetch_dividends(figis, request, authorization=authorization)

    settings = request.model_dump(mode="json")
    if settings.get("trading_start_date") is None:
        settings["trading_start_date"] = settings["start_date"]
    if settings["freq"] is None:
        settings["freq"] = "1h" if request.interval == "CANDLE_INTERVAL_HOUR" else "1D"
    result = await asyncio.to_thread(
        report_factory,
        subject_name,
        stocks,
        prices,
        settings,
        dividends_info=dividends_info,
    )

    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text(
        json.dumps(result, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    return result


async def fetch_stocks(
    request: BacktestRunRequest,
    *,
    authorization: str | None,
    tickers: tuple[str, ...] = (),
) -> list[dict[str, Any]]:
    return await fetch_stocks_by_class_code(
        request.class_code, authorization=authorization, tickers=tickers
    )


async def fetch_stocks_by_class_code(
    class_code: str, *, authorization: str | None, tickers: tuple[str, ...] = ()
) -> list[dict[str, Any]]:
    params = [("class_code", class_code), *(("tickers", ticker) for ticker in tickers)]
    async with httpx.AsyncClient(timeout=None) as client:
        response = await client.get(
            f"{DATA_BACKEND_BASE_URL}/stocks",
            params=params,
            headers=auth_headers(authorization),
        )
    payload = handle_data_response(response)
    return payload.get("items", [])


async def enrich_cached_backtest(
    payload: dict[str, Any], *, authorization: str | None
) -> dict[str, Any]:
    if backtest_payload_has_sectors(payload):
        return payload

    class_code = (
        payload.get("metadata", {}).get("settings", {}).get("class_code", "TQBR")
    )
    stocks = await fetch_stocks_by_class_code(
        str(class_code), authorization=authorization
    )
    return enrich_backtest_payload_with_stocks(payload, stocks)


def backtest_payload_has_sectors(payload: dict[str, Any]) -> bool:
    for record in payload.get("rebalance_weights", []):
        for weight in record.get("weights", []):
            if weight.get("sector"):
                return True
    return False


async def fetch_prices(
    figis: list[str],
    request: BacktestRunRequest,
    *,
    authorization: str | None,
) -> pd.DataFrame:
    params: list[tuple[str, str]] = [("figis", figi) for figi in figis] + [
        ("class_code", request.class_code),
        ("start_date", request.start_date.isoformat()),
        ("end_date", request.end_date.isoformat()),
        ("interval", request.interval),
        ("is_complete", "true"),
    ]
    async with httpx.AsyncClient(timeout=None) as client:
        response = await client.get(
            f"{DATA_BACKEND_BASE_URL}/prices",
            params=params,
            headers=auth_headers(authorization),
        )
    payload = handle_data_response(response)
    prices = pd.DataFrame(payload.get("items", []))
    # Broker responses omit interval metadata; retain the requested interval so
    # hourly ML strategies can reject incompatible daily/minute inputs.
    if "candle_interval" not in prices:
        prices["candle_interval"] = request.interval
    return prices


async def fetch_dividends(
    figis: list[str],
    request: BacktestRunRequest,
    *,
    authorization: str | None,
) -> pd.DataFrame:
    params: list[tuple[str, str]] = [("figis", figi) for figi in figis] + [
        ("class_code", request.class_code),
        ("end_date", request.end_date.isoformat()),
    ]
    async with httpx.AsyncClient(timeout=None) as client:
        response = await client.get(
            f"{DATA_BACKEND_BASE_URL}/dividends",
            params=params,
            headers=auth_headers(authorization),
        )
    payload = handle_data_response(response)
    return pd.DataFrame(payload.get("items", []))


def handle_data_response(response: httpx.Response) -> dict[str, Any]:
    if response.is_success:
        return response.json()
    try:
        detail = response.json().get("detail", response.text)
    except ValueError:
        detail = response.text
    raise HTTPException(
        status_code=502,
        detail=f"Data backend request failed: {detail}",
    )


def auth_headers(authorization: str | None) -> dict[str, str]:
    return {"Authorization": authorization} if authorization else {}
